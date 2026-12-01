//! The Rust port of the Messages API request path, and the parity diff.
//!
//! It has the six bugs a first port tends to have. Find them with the loops in
//! the README instead of reading this file for them.

use serde_json::{Value, json};

/// Checkpoints in order: (step, pieces). Python produces the same shape.
pub type Checkpoints = Vec<(String, Vec<String>)>;

const DEFAULT_CONTEXT: u64 = 200_000;

pub fn validate(req: &Value) -> String {
    let model = req["model"].as_str().unwrap_or_default();
    if !["claude-big", "claude-small"].contains(&model) {
        return "error:unknown_model".into();
    }
    if req["context_tokens"].as_u64().unwrap_or(0) > DEFAULT_CONTEXT {
        return "error:context_too_long".into();
    }
    "ok".into()
}

pub fn resolve(req: &Value) -> String {
    let settings = json!({
        "max_tokens": req.get("max_tokens").and_then(Value::as_u64).unwrap_or(4096),
        "thinking": req.get("thinking").and_then(Value::as_bool).unwrap_or(false),
    });
    to_json(&settings)
}

/// Pieces: system, tools, messages.
pub fn build_prompt(req: &Value) -> Vec<String> {
    let system = req["system"].as_str().unwrap_or_default().trim().to_owned();
    let tools = to_json(req.get("tools").unwrap_or(&json!([])));
    let messages = req["messages"]
        .as_array()
        .into_iter()
        .flatten()
        .map(|m| format!("{}: {}", m["role"].as_str().unwrap_or_default(), m["content"].as_str().unwrap_or_default()))
        .collect::<Vec<_>>()
        .join("\n\n");
    vec![system, tools, messages]
}

/// The model ran once, in Python. Its output is replayed here.
pub fn parse_output(model_output: &Value) -> String {
    let mut blocks = vec![];
    if let Some(text) = model_output["text"].as_str() {
        blocks.push(json!({"type": "text", "text": text}));
    }
    for call in model_output["tool_calls"].as_array().into_iter().flatten() {
        blocks.push(json!({"type": "tool_use", "name": call["name"], "input": call["input"]}));
    }
    to_json(&Value::Array(blocks))
}

pub fn usage(prompt: &[String], output: &str, req: &Value) -> String {
    let input: usize = prompt.iter().map(String::len).sum();
    let _cached = req.get("cache_read_tokens").and_then(Value::as_u64).unwrap_or(0);
    to_json(&json!({"input_tokens": input / 4, "output_tokens": output.len() / 4}))
}

fn to_json(value: &Value) -> String {
    serde_json::to_string(value).expect("a Value always serializes")
}

/// Run the whole path. A rejected request stops after `validate`, as in Python.
pub fn run(req: &Value, model_output: &Value) -> Checkpoints {
    let verdict = validate(req);
    if verdict != "ok" {
        return vec![("validate".into(), vec![verdict])];
    }
    let prompt = build_prompt(req);
    let output = parse_output(model_output);
    let usage = usage(&prompt, &output, req);
    vec![
        ("validate".into(), vec![verdict]),
        ("resolve".into(), vec![resolve(req)]),
        ("build_prompt".into(), prompt),
        ("parse_output".into(), vec![output]),
        ("usage".into(), vec![usage]),
    ]
}

/// Where two runs first part ways. It holds positions and lengths, never text,
/// so it can leave the process.
#[derive(Debug, PartialEq)]
pub struct Diff {
    pub step: String,
    pub piece: usize,
    pub first_diff: usize,
    pub python_len: usize,
    pub rust_len: usize,
}

impl Diff {
    /// One bug tends to leave the same fingerprint on every request it touches.
    pub fn fingerprint(&self) -> String {
        let delta = self.rust_len as i64 - self.python_len as i64;
        format!("{}/{}@{} Δ{delta:+}", self.step, self.piece, self.first_diff)
    }
}

/// The first checkpoint where Python and Rust differ, in step order.
pub fn first_diff(python: &Checkpoints, rust: &Checkpoints) -> Option<Diff> {
    let empty = vec![];
    for i in 0..python.len().max(rust.len()) {
        let (step, py) = python.get(i).map(|(s, p)| (s, p)).unwrap_or((&rust[i].0, &empty));
        let rs = rust.get(i).map(|(_, p)| p).unwrap_or(&empty);
        for piece in 0..py.len().max(rs.len()) {
            let (a, b) = (py.get(piece).map_or(&b""[..], |s| s.as_bytes()), rs.get(piece).map_or(&b""[..], |s| s.as_bytes()));
            if a != b {
                let first_diff = a.iter().zip(b).position(|(x, y)| x != y).unwrap_or(a.len().min(b.len()));
                return Some(Diff { step: step.clone(), piece, first_diff, python_len: a.len(), rust_len: b.len() });
            }
        }
    }
    None
}

/// Parse Python's checkpoints off the wire: `[[step, [piece, ...]], ...]`.
pub fn checkpoints_from(value: &Value) -> Checkpoints {
    value
        .as_array()
        .into_iter()
        .flatten()
        .map(|pair| {
            let step = pair[0].as_str().unwrap_or_default().to_owned();
            let pieces = pair[1].as_array().into_iter().flatten().map(|p| p.as_str().unwrap_or_default().to_owned()).collect();
            (step, pieces)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cp(step: &str, pieces: &[&str]) -> Checkpoints {
        vec![(step.into(), pieces.iter().map(|s| s.to_string()).collect())]
    }

    #[test]
    fn same_runs_have_no_diff() {
        assert_eq!(first_diff(&cp("a", &["x", "y"]), &cp("a", &["x", "y"])), None);
    }

    #[test]
    fn diff_points_at_the_first_byte_and_piece() {
        let d = first_diff(&cp("build_prompt", &["same", "abcX"]), &cp("build_prompt", &["same", "abcYZ"])).unwrap();
        assert_eq!(d.fingerprint(), "build_prompt/1@3 Δ+1");
    }

    #[test]
    fn a_prefix_differs_at_its_end() {
        let d = first_diff(&cp("s", &["ab\n"]), &cp("s", &["ab"])).unwrap();
        assert_eq!((d.first_diff, d.python_len, d.rust_len), (2, 3, 2));
    }

    #[test]
    fn the_record_carries_no_text() {
        let secret = "card 4111 1111 1111 1111";
        let d = first_diff(&cp("s", &[secret]), &cp("s", &["card"])).unwrap();
        assert!(!format!("{d:?}{}", d.fingerprint()).contains("4111"));
    }
}
