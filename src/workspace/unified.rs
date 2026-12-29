//! Strict text-only Git patches for local preview. Match both paths against
//! the existing selection and every hunk against its declared position. Never
//! open a patch-supplied path, execute Git or search for a nearby match.
use super::{Edit, MAX_EDITS, MAX_FILE, Proposal, Source};
use anyhow::{Context, Result, bail, ensure};
use std::{iter::Peekable, str::SplitInclusive};

type Lines<'a> = Peekable<SplitInclusive<'a, char>>;

fn header<'a>(lines: &mut Lines<'a>, prefix: &str) -> Result<&'a str> {
    let line = lines.next().context("Truncated diff")?;
    let value = line
        .strip_prefix(prefix)
        .context("Unexpected diff header")?;
    Ok(value.trim_end_matches(['\r', '\n', '\t']))
}

fn number(s: &str) -> Result<usize> {
    ensure!(
        !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()),
        "Invalid hunk number"
    );
    let n = s.parse::<usize>()?;
    ensure!(n <= MAX_FILE, "Hunk outside file limit");
    Ok(n)
}

fn range(s: &str) -> Result<(usize, usize)> {
    let (start, count) = s.split_once(',').unwrap_or((s, "1"));
    let count = number(count)?;
    // For insertion or deletion, an empty range starts *after* this line.
    let start = number(start)?
        .checked_sub(usize::from(count != 0))
        .context("Invalid line zero")?;
    Ok((start, count))
}

fn index_line(s: &str) -> bool {
    let hashes = match s.split_once(' ') {
        Some((hashes, "100644" | "100755")) => hashes,
        None => s,
        _ => return false,
    };
    hashes.split_once("..").is_some_and(|(a, b)| {
        [a, b]
            .iter()
            .all(|h| (1..=64).contains(&h.len()) && h.bytes().all(|c| c.is_ascii_hexdigit()))
    })
}

fn file_header(lines: &mut Lines<'_>, files: &[Source]) -> Result<usize> {
    let git = if lines
        .peek()
        .is_some_and(|line| line.starts_with("diff --git "))
    {
        Some(header(lines, "diff --git ")?)
    } else {
        None
    };
    let new_file = lines
        .next_if(|s| s.trim_end() == "new file mode 100644")
        .is_some();
    if lines.peek().is_some_and(|line| line.starts_with("index ")) {
        ensure!(
            index_line(header(lines, "index ")?),
            "Unsupported Git index line"
        );
    }
    let old = header(lines, "--- ")?;
    let path = header(lines, "+++ b/")?;
    let i = files
        .iter()
        .position(|f| f.path == path)
        .context("Diff outside selected files")?;
    ensure!(
        git.is_none_or(|s| s == format!("a/{path} b/{path}")),
        "Inconsistent Git paths"
    );
    if files[i].create {
        ensure!(old == "/dev/null", "Expected a new file");
    } else {
        ensure!(
            !new_file && old.strip_prefix("a/") == Some(path),
            "Expected an existing selected file"
        );
    }
    Ok(i)
}

fn patch(lines: &mut Lines<'_>, source: &Source, hunks: &mut usize) -> Result<String> {
    let old: Vec<_> = source.text.split_inclusive('\n').collect();
    let (mut cursor, mut written) = (0, 0);
    let mut output = String::new();
    let mut changed = false;
    while lines.peek().is_some_and(|s| s.starts_with("@@ -")) {
        *hunks += 1;
        ensure!(*hunks <= MAX_EDITS, "Too many diff hunks");
        let info = header(lines, "@@ -")?;
        let (ranges, label) = info.split_once(" @@").context("Invalid hunk header")?;
        ensure!(
            label.is_empty() || label.starts_with(' '),
            "Invalid hunk label"
        );
        let (a, b) = ranges.split_once(" +").context("Missing hunk range")?;
        let (start, mut remove) = range(a)?;
        let (dest, mut add) = range(b)?;
        ensure!(
            start >= cursor && start + remove <= old.len() && dest == written + (start - cursor),
            "Overlapping or misplaced diff hunk"
        );
        ensure!(remove + add > 0, "Empty diff hunk");
        if start != cursor {
            ensure!(
                output.is_empty() || output.ends_with('\n'),
                "Missing final newline"
            );
            for line in &old[cursor..start] {
                output.push_str(line);
            }
        }
        cursor = start;
        written = dest;
        while remove != 0 || add != 0 {
            let line = lines.next().context("Incomplete diff hunk")?;
            let Some((&kind, _)) = line.as_bytes().split_first() else {
                bail!("Missing hunk line")
            };
            ensure!(
                matches!(kind, b' ' | b'+' | b'-') && line.ends_with('\n'),
                "Invalid hunk line"
            );
            let mut text = &line[1..];
            if lines
                .next_if(|s| s.trim_end_matches(['\n', '\r']) == "\\ No newline at end of file")
                .is_some()
            {
                text = &text[..text.len() - 1];
                ensure!(!text.is_empty(), "Empty final line marker");
            }
            if kind != b'+' {
                ensure!(
                    remove > 0 && old.get(cursor) == Some(&text),
                    "Diff does not match the original"
                );
                cursor += 1;
                remove -= 1;
            }
            if kind != b'-' {
                ensure!(
                    add > 0 && (output.is_empty() || output.ends_with('\n')),
                    "Invalid new line count"
                );
                ensure!(
                    output.len() + text.len() <= MAX_FILE,
                    "Proposed file exceeds 128 KiB"
                );
                output.push_str(text);
                written += 1;
                add -= 1;
            }
            changed |= kind != b' ';
        }
    }
    ensure!(changed, "Expected a diff hunk with changes");
    ensure!(
        cursor == old.len() || output.is_empty() || output.ends_with('\n'),
        "Invalid final newline marker"
    );
    for line in &old[cursor..] {
        output.push_str(line);
    }
    Ok(output)
}

impl Proposal {
    pub(crate) fn from_unified(files: &[Source], input: &str) -> Result<Self> {
        let mut lines = input.split_inclusive('\n').peekable();
        let mut edits = Vec::<Edit>::new();
        let mut hunks = 0;
        while lines.peek().is_some() {
            let i = file_header(&mut lines, files)?;
            let file = Some(i + 1);
            ensure!(
                !edits.iter().any(|e| e.file == file),
                "Duplicate file section"
            );
            let after = patch(&mut lines, &files[i], &mut hunks)?;
            edits.push(Edit {
                file,
                before: files[i].text.clone(),
                after,
            });
        }
        // Share the same limits and approval rules as exact-span proposals.
        Self::from_edits(files, edits)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file(text: &str) -> Source {
        Source {
            path: "data.txt".into(),
            text: text.into(),
            create: false,
        }
    }

    #[test]
    fn round_trip_file_boundaries_and_line_endings() -> Result<()> {
        for eol in ["\n", "\r\n"] {
            for before in ["", "\n", "first", "α\nbeta", "α\nbeta\n", "1\n\n2\n3\n"] {
                let source = file(&before.replace('\n', eol));
                for after in ["1", "last\n", "α\nbeta", "\n", "α\nbeta\n", "1\n3\n"] {
                    let after = after.replace('\n', eol);
                    if source.text == after {
                        continue;
                    }
                    let diff = Proposal::replace_file(&source, after.clone())?.preview();
                    let result = Proposal::from_unified(std::slice::from_ref(&source), &diff)?;
                    assert_eq!(result.revised()[0].text, after);
                    assert_eq!(result.preview(), diff);
                }
            }
        }
        Ok(())
    }

    #[test]
    fn zero_context_insertions_and_deletions_have_different_offsets() -> Result<()> {
        let diff = "--- a/data.txt\n+++ b/data.txt\n@@ -0,0 +1 @@\n+start\n@@ -2 +2,0 @@\n-b\n@@ -3,0 +4 @@\n+end\n";
        let files = [file("a\nb\nc\n")];
        let change = Proposal::from_unified(&files, diff)?;
        assert_eq!(change.revised()[0].text, "start\na\nc\nend\n");
        assert!(Proposal::from_unified(&files, &diff.replace("+2,0", "+3,0")).is_err());
        Ok(())
    }

    #[test]
    fn limit_hunk_count_even_when_each_edit_is_small() {
        let mut input = "--- a/data.txt\n+++ b/data.txt\n".to_owned();
        let files = [file(&"a\n".repeat(MAX_EDITS + 1))];
        for i in 1..=MAX_EDITS {
            input.push_str(&format!("@@ -{i} +{i} @@\n-a\n+b\n"));
        }
        assert!(Proposal::from_unified(&files, &input).is_ok());
        input.push_str("@@ -65 +65 @@\n-a\n+b\n");
        assert!(Proposal::from_unified(&files, &input).is_err());
    }
}
