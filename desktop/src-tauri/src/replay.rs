//! Portable camera recordings. No event text, IDs, labels, paths or file streams.
use serde_json::{json, Value};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};

const MAX_BYTES: u64 = 1 << 20;
const BAD: &str = "INVALID_REPLAY";

fn valid(model: &Value) -> bool {
    if model.as_object().map(|o| o.len()) != Some(3)
        || (model["version"] != 1 && model["version"] != 2)
    {
        return false;
    }
    let Some(run) = model["run"].as_str() else {
        return false;
    };
    if run.len() != 64 || !run.bytes().all(|v| v.is_ascii_hexdigit()) {
        return false;
    }
    let Some(frames) = model["frames"].as_array() else {
        return false;
    };
    if frames.is_empty() || frames.len() > 6000 {
        return false;
    }
    let mut prior = 0;
    for (index, frame) in frames.iter().enumerate() {
        let Some(values) = frame.as_array() else {
            return false;
        };
        if values.len() != 9
            || !values
                .iter()
                .all(|x| x.as_f64().is_some_and(|n| n.abs() <= 300000.0))
        {
            return false;
        }
        let Some(ms) = values[0].as_u64() else {
            return false;
        };
        if (index == 0 && ms != 0) || ms < prior || ms > 300000 {
            return false;
        }
        prior = ms;
        if !values[4..7]
            .iter()
            .all(|x| x.as_i64().is_some_and(|n| (-1..=1000).contains(&n)))
        {
            return false;
        }
    }
    true
}

pub fn dispatch(method: &str, params: &Value) -> Result<Value, String> {
    let dialog = rfd::FileDialog::new().add_filter("TraceGraph replay", &["tgreplay"]);
    if method == "save_replay" {
        let model = &params["model"];
        if !valid(model) {
            return Err(BAD.into());
        }
        let data = serde_json::to_vec(model).map_err(|_| BAD)?;
        if data.len() > MAX_BYTES as usize {
            return Err(BAD.into());
        }
        let Some(mut path) = dialog.set_file_name("TraceGraph.tgreplay").save_file() else {
            return Ok(json!({"cancelled":true}));
        };
        path.set_extension("tgreplay");
        let mut f = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .map_err(|_| "NEW_FILE_REQUIRED")?;
        f.write_all(&data)
            .and_then(|_| f.sync_all())
            .map_err(|_| "SAVE_FAILED")?;
        return Ok(json!({"ok":true}));
    }
    if method != "open_replay" {
        return Err("INVALID_METHOD".into());
    }
    let Some(path) = dialog.pick_file() else {
        return Ok(json!({"cancelled":true}));
    };
    if path.is_symlink()
        || !path.is_file()
        || !path
            .extension()
            .is_some_and(|x| x.eq_ignore_ascii_case("tgreplay"))
    {
        return Err(BAD.into());
    }
    let mut data = Vec::new();
    File::open(&path)
        .map_err(|_| BAD)?
        .take(MAX_BYTES + 1)
        .read_to_end(&mut data)
        .map_err(|_| BAD)?;
    if data.len() > MAX_BYTES as usize {
        return Err(BAD.into());
    }
    let model: Value = serde_json::from_slice(&data).map_err(|_| BAD)?;
    if !valid(&model) {
        return Err(BAD.into());
    }
    Ok(json!({"model":model}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_non_camera_data() {
        let mut data =
            json!({"run":"a".repeat(64),"version":1,"frames":[[0,0.5,0.6,1,-1,1,2,0,0]]});
        assert!(valid(&data));
        data["version"] = json!(3);
        assert!(!valid(&data));
        data["version"] = json!(2);
        assert!(valid(&data));
        data["frames"][0][0] = json!(123);
        assert!(!valid(&data));
        data["frames"][0][0] = json!(0);
        data["frames"][0][1] = json!("label");
        assert!(!valid(&data));
        data["frames"][0][1] = json!(0.5);
        data["extra"] = json!("hidden");
        assert!(!valid(&data));
    }
}
