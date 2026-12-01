//! Inner loop: `{request, model_output, checkpoints}` on stdin, the diff and
//! Rust's own checkpoints on stdout. No network, no telemetry, well under a second.

use messages_api_rust::{checkpoints_from, first_diff, run};
use serde_json::{Value, json};

fn main() -> anyhow::Result<()> {
    let body: Value = serde_json::from_reader(std::io::stdin())?;
    let rust = run(&body["request"], &body["model_output"]);
    let diff = first_diff(&checkpoints_from(&body["checkpoints"]), &rust).map(|d| {
        json!({"step": d.step, "piece": d.piece, "first_diff": d.first_diff,
               "python_len": d.python_len, "rust_len": d.rust_len, "fingerprint": d.fingerprint()})
    });
    println!("{}", json!({"match": diff.is_none(), "diff": diff, "rust": rust}));
    Ok(())
}
