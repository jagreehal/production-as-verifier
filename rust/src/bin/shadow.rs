//! The shadow: Python forwards each request, the model output it replayed and its
//! own checkpoints. Rust runs the same path, diffs in memory, and exports only
//! the shape of the difference. Nothing it does reaches the customer or billing.

use axum::{Json, Router, http::StatusCode, routing::post};
use messages_api_rust::{checkpoints_from, first_diff, run};
use serde_json::{Value, json};

async fn shadow(Json(body): Json<Value>) -> StatusCode {
    autotel::trace("parity.shadow", |ctx| async move {
        let req = &body["request"];
        // Facts about the request, never its text, so builds compare like with like.
        ctx.set_attribute("parity.run_id", body["run_id"].clone());
        ctx.set_attribute("request.model", req["model"].clone());
        ctx.set_attribute("request.has_tools", req["tools"].as_array().is_some_and(|t| !t.is_empty()));
        ctx.set_attribute("request.thinking", req["thinking"].as_bool().unwrap_or(false));

        let rust = run(req, &body["model_output"]);
        match first_diff(&checkpoints_from(&body["checkpoints"]), &rust) {
            None => {
                ctx.set_attribute("parity.match", true);
            }
            Some(d) => {
                ctx.set_attribute("parity.match", false);
                ctx.set_attribute("parity.fingerprint", d.fingerprint());
                ctx.add_event(
                    "parity.diff",
                    [
                        ("step", json!(d.step)),
                        ("piece", json!(d.piece)),
                        ("first_diff", json!(d.first_diff)),
                        ("python_len", json!(d.python_len)),
                        ("rust_len", json!(d.rust_len)),
                        ("fingerprint", json!(d.fingerprint())),
                    ],
                );
            }
        }
    })
    .await;
    StatusCode::NO_CONTENT
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let _telemetry = autotel::init(autotel::config!().with_tracing_subscriber())?;
    let app = Router::new().route("/shadow", post(shadow)).layer(autotel::axum::layer());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:3000").await?;
    tracing::info!("shadow listening on :3000");
    axum::serve(listener, app).with_graceful_shutdown(autotel::shutdown_signal()).await?;
    Ok(())
}
