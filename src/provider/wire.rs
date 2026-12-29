//! HTTP model prefixes pick the request format on the already selected endpoint.
//! No endpoint discovery, retries on other paths, or automatic credential changes.
use super::{ChatRequest, OutputCutoff, content, diagnosis, reported_limit, stream_line};
use crate::images::Image;
use anyhow::{Context, Result, bail, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::borrow::Cow;

#[derive(Clone, Copy, PartialEq)]
pub(super) enum Wire {
    Chat,
    Responses,
    Messages,
}

impl Wire {
    pub fn select(model: &str) -> Result<(Self, &str)> {
        let pair = match model.split_once(':') {
            Some(("responses", name)) => (Self::Responses, name),
            Some(("messages", name)) => (Self::Messages, name),
            Some(("chat-completions", name)) => (Self::Chat, name),
            _ => (Self::Chat, model),
        };
        ensure!(!pair.1.trim().is_empty(), "Missing HTTP model name");
        Ok(pair)
    }

    pub fn path(self) -> &'static str {
        match self {
            Self::Chat => "/chat/completions",
            Self::Responses => "/responses",
            Self::Messages => "/messages",
        }
    }

    pub fn request(
        self,
        model: &str,
        history: &[Value],
        images: &[Image],
        stream: bool,
    ) -> Result<Vec<u8>> {
        // Leave the common path allocation-free until serialization.
        let mut messages = Cow::Borrowed(history);
        if !images.is_empty() {
            let last = messages
                .to_mut()
                .last_mut()
                .context("Missing image prompt")?;
            ensure!(last["role"] == "user", "Images require a user prompt");
            let text = last["content"].take();
            let kind = if self == Self::Responses {
                "input_text"
            } else {
                "text"
            };
            let mut parts = vec![json!({"type":kind, "text":text})];
            parts.extend(images.iter().map(|image| match self {
                Self::Chat => image.url(),
                Self::Responses => json!({"type":"input_image", "image_url":image.data_url()}),
                Self::Messages => json!({"type":"image","source":{
                    "type":"base64","media_type":format!("image/{}",image.format),
                    "data":STANDARD.encode(&image.bytes)
                }}),
            }));
            last["content"] = Value::Array(parts);
        }
        if self == Self::Chat {
            return Ok(serde_json::to_vec(&ChatRequest {
                model,
                messages,
                stream,
            })?);
        }
        let mut body = json!({"model":model,"stream":stream});
        match self {
            Self::Chat => unreachable!(),
            Self::Responses => {
                body["store"] = false.into();
                body["input"] = Value::Array(messages.into_owned());
            }
            Self::Messages => {
                let mut system = Vec::new();
                let mut conversation = Vec::new();
                for mut item in messages.into_owned() {
                    match item["role"].as_str() {
                        Some("system" | "developer") if conversation.is_empty() => {
                            system.push(
                                item["content"]
                                    .take()
                                    .as_str()
                                    .context("Expected system text")?
                                    .to_owned(),
                            );
                        }
                        Some("user" | "assistant") => conversation.push(item),
                        _ => bail!("Unsupported Messages history role or system message position"),
                    }
                }
                if !system.is_empty() {
                    body["system"] = system.join("\n\n").into();
                }
                body["messages"] = Value::Array(conversation);
                body["max_tokens"] = 8192.into();
            }
        }
        Ok(serde_json::to_vec(&body)?)
    }

    pub fn content(self, value: &Value) -> Result<String> {
        let mut text = String::new();
        match self {
            Self::Chat => return Ok(content(value)?.to_owned()),
            Self::Responses => {
                if value["status"] == "incomplete"
                    && value["incomplete_details"]["reason"] == "max_output_tokens"
                {
                    return Err(OutputCutoff.into());
                }
                ensure!(
                    value["status"] == "completed",
                    "Incomplete Responses result"
                );
                for item in value["output"]
                    .as_array()
                    .context("Missing response output")?
                {
                    if item["type"] == "reasoning" {
                        continue;
                    }
                    ensure!(
                        item["type"] == "message"
                            && item["role"] == "assistant"
                            && (item["status"].is_null() || item["status"] == "completed"),
                        "Expected a completed assistant message"
                    );
                    for part in item["content"]
                        .as_array()
                        .context("Missing response content")?
                    {
                        ensure!(
                            part["type"] == "output_text",
                            "Expected plain assistant text"
                        );
                        text.push_str(part["text"].as_str().context("Missing output text")?);
                    }
                }
            }
            Self::Messages => {
                complete(&value["stop_reason"])?;
                for block in value["content"]
                    .as_array()
                    .context("Missing message content")?
                {
                    match block["type"].as_str() {
                        Some("text") => {
                            text.push_str(block["text"].as_str().context("Missing message text")?)
                        }
                        Some("thinking" | "redacted_thinking") => {}
                        _ => bail!("Expected plain assistant text"),
                    }
                }
            }
        }
        ensure!(!text.trim().is_empty(), "No text response");
        Ok(text)
    }
}

fn complete(reason: &Value) -> Result<()> {
    if reason == "max_tokens" {
        return Err(OutputCutoff.into());
    }
    ensure!(
        matches!(reason.as_str(), Some("end_turn" | "stop_sequence")),
        "Model stopped before completing the message"
    );
    Ok(())
}

pub(super) struct Decoder {
    wire: Wire,
    ended: bool,
}

impl Decoder {
    pub fn new(wire: Wire) -> Self {
        Self { wire, ended: false }
    }

    pub fn line(&mut self, line: &[u8], text: &mut String) -> Result<bool> {
        if self.wire == Wire::Chat {
            return stream_line(line, text);
        }
        let Some(data) = std::str::from_utf8(line)?.trim().strip_prefix("data:") else {
            return Ok(false);
        };
        let data = data.trim();
        if data.is_empty() {
            return Ok(false);
        }
        ensure!(data != "[DONE]", "Missing provider completion event");
        let event: Value = serde_json::from_str(data)?;
        let kind = event["type"]
            .as_str()
            .context("Missing provider event type")?;
        if matches!(kind, "error" | "response.failed") || !event["error"].is_null() {
            let error = if !event["error"].is_null() {
                &event["error"]
            } else if !event["response"]["error"].is_null() {
                &event["response"]["error"]
            } else {
                &event
            };
            if text.is_empty()
                && let Some(limit) = reported_limit(error)
            {
                return Err(limit.into());
            }
            bail!("{}", diagnosis(error));
        }
        match (self.wire, kind) {
            (Wire::Responses, "response.output_text.delta") => {
                text.push_str(event["delta"].as_str().context("Missing output delta")?);
            }
            (Wire::Responses, "response.completed") => {
                let response = &event["response"];
                ensure!(
                    response["status"] == "completed",
                    "Incomplete Responses stream"
                );
                // A complete output snapshot lets us catch missing deltas.
                if !response["output"].is_null() {
                    let full = self.wire.content(response)?;
                    if text.is_empty() {
                        *text = full;
                    } else {
                        ensure!(*text == full, "Incomplete Responses stream");
                    }
                }
                return Ok(true);
            }
            (Wire::Responses, "response.incomplete")
                if event["response"]["incomplete_details"]["reason"] == "max_output_tokens" =>
            {
                return Err(OutputCutoff.into());
            }
            (
                Wire::Responses,
                "response.incomplete" | "response.refusal.delta" | "response.refusal.done",
            ) => {
                bail!("No complete text response");
            }
            (Wire::Messages, "content_block_start") => {
                match event["content_block"]["type"].as_str() {
                    Some("text") => {
                        text.push_str(event["content_block"]["text"].as_str().unwrap_or_default())
                    }
                    Some("thinking" | "redacted_thinking") => {}
                    _ => bail!("Expected plain assistant text"),
                }
            }
            (Wire::Messages, "content_block_delta") => match event["delta"]["type"].as_str() {
                Some("text_delta") => text.push_str(
                    event["delta"]["text"]
                        .as_str()
                        .context("Missing message delta")?,
                ),
                Some("thinking_delta" | "signature_delta" | "citations_delta") => {}
                _ => bail!("Expected plain assistant text"),
            },
            (Wire::Messages, "message_delta") if !event["delta"]["stop_reason"].is_null() => {
                complete(&event["delta"]["stop_reason"])?;
                self.ended = true;
            }
            (Wire::Messages, "message_stop") => {
                ensure!(self.ended, "Missing message stop reason");
                return Ok(true);
            }
            _ => {}
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_preserve_image_bytes_and_roles() -> Result<()> {
        let history = [
            json!({"role":"system","content":"first"}),
            json!({"role":"user","content":"question"}),
            json!({"role":"assistant","content":"answer"}),
            json!({"role":"user","content":"image"}),
        ];
        let images = [Image {
            bytes: vec![1, 2, 3],
            format: "png",
        }];
        let body = |wire: Wire| -> Result<Value> {
            Ok(serde_json::from_slice(
                &wire.request("id", &history, &images, true)?,
            )?)
        };
        let r = body(Wire::Responses)?;
        assert_eq!(
            r["input"][3]["content"][1]["image_url"],
            "data:image/png;base64,AQID"
        );
        assert_eq!(r["input"][3]["content"][0]["type"], "input_text");
        let a = body(Wire::Messages)?;
        assert_eq!(a["system"], "first");
        assert_eq!(a["messages"][1], history[2]);
        assert_eq!(a["messages"][2]["content"][1]["source"]["data"], "AQID");
        assert_eq!(
            a["messages"][2]["content"][1]["source"]["media_type"],
            "image/png"
        );
        assert_eq!(history[3]["content"], "image");
        Ok(())
    }

    #[test]
    fn stream_completion_cannot_repair_dropped_deltas() {
        let mut d = Decoder::new(Wire::Responses);
        let mut text = "partial".to_string();
        let line = br#"data: {"type":"response.completed","response":{"status":"completed","output":[{"type":"message","role":"assistant","content":[{"type":"output_text","text":"partial message"}]}]}}"#;
        assert!(d.line(line, &mut text).is_err());
    }
}
