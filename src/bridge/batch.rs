//! A single machine-readable request for shell pipelines and CI.
use super::{MAX_FRAME, Scope, Session, acp, emit, mcp};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::io::{self, IsTerminal, Read};

#[derive(Clone, Copy, PartialEq)]
pub enum Operation {
    Ask,
    Check,
    Preview,
    Edit,
    Solve,
}

impl Operation {
    pub fn select(check: bool, preview: bool, edit: bool, solve: bool) -> Result<Self> {
        match (check, preview, edit, solve) {
            (false, false, false, false) => Ok(Self::Ask),
            (true, false, false, false) => Ok(Self::Check),
            (false, true, false, false) => Ok(Self::Preview),
            (false, false, true, false) => Ok(Self::Edit),
            (false, false, false, true) => Ok(Self::Solve),
            _ => bail!("Select one JSON operation."),
        }
    }

    pub fn offline(self) -> bool {
        matches!(self, Self::Check | Self::Preview)
    }

    fn name(self) -> &'static str {
        match self {
            Self::Ask => "ask",
            Self::Check => "check",
            Self::Preview => "preview",
            Self::Edit => "edit",
            Self::Solve => "solve",
        }
    }

    async fn execute(self, session: &Session, mut task: String) -> Result<Value> {
        let scope = Scope::new(session)?;
        if self == Self::Check {
            ensure!(
                !scope.tests.is_empty(),
                "Select --test or --pytest for --check."
            );
            return mcp::call(&scope, "totem_check", &Value::Null).await;
        }
        let limit = if self == Self::Preview {
            MAX_FRAME
        } else {
            32_000
        };
        if task.is_empty() && !io::stdin().is_terminal() {
            io::stdin()
                .take(limit as u64 + 1)
                .read_to_string(&mut task)?;
        }
        let input = task.trim();
        ensure!(
            !input.is_empty() && task.len() <= limit,
            "Supply 1 to {limit} bytes of input."
        );
        match self {
            Self::Check => unreachable!(),
            Self::Preview => {
                ensure!(!scope.files.is_empty(), "Select a source for --preview.");
                if task.starts_with("diff --git ") || task.starts_with("--- ") {
                    // Whitespace in hunk bodies is significant, including the final LF.
                    let patch = crate::workspace::Proposal::from_unified(&scope.files, &task)?;
                    return mcp::evaluate(&scope, Some(patch)).await;
                }
                let args = serde_json::from_str(input).context("Expected a JSON edits object")?;
                mcp::call(&scope, "totem_preview", &args).await
            }
            Self::Ask => {
                let answer = acp::answer(&scope, &Default::default(), input).await?;
                Ok(json!({"status":"answered","verified":false,"answer":answer}))
            }
            Self::Edit | Self::Solve => {
                let (proposal, attempts) = session
                    .scoped_proposal(input, &scope.files, &scope.tests, self == Self::Solve)
                    .await?;
                let verified = !proposal.checked.is_empty();
                Ok(json!({
                    "status":if verified { "passed" } else { "untested" },
                    "verified":verified, "attempts":attempts, "diff":proposal.preview(),
                    "baselinePassed":verified.then_some(proposal.baseline_passed)
                }))
            }
        }
    }

    pub fn error(self, stage: &str) -> Result<()> {
        emit(
            json!({"version":1,"operation":self.name(),"status":"error","stage":stage,
                    "ok":false,"verified":false,"applied":false}),
        )
    }

    pub async fn run(self, session: &Session, task: String) -> Result<()> {
        let mut data = match self.execute(session, task).await {
            Ok(value) => value,
            Err(err) => {
                // The machine channel must never contain provider bodies,
                // test logs, private paths or partial model output on failure.
                self.error("execution")?;
                return Err(err);
            }
        };
        let ok = data["status"] != "failed";
        if !ok && let Some(map) = data.as_object_mut() {
            map.remove("diff");
        }
        data["version"] = 1.into();
        data["operation"] = self.name().into();
        data["ok"] = ok.into();
        data["applied"] = false.into();
        emit(data)?;
        ensure!(ok, "Selected checks failed");
        Ok(())
    }
}
