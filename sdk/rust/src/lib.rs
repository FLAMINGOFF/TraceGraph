//! One-shot gateway calls. Transport must pin the origin and use mutual TLS.
use serde_json::{json, Value};
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};

pub struct Login<'a> {
    pub password: &'a str,
    pub assertion: Option<&'a str>,
    pub nonce: Option<&'a str>,
}
pub trait Transport {
    fn post(&self, path: &str, body: &[u8]) -> io::Result<Vec<u8>>;
}
pub struct Client<T: Transport>(pub T);
const MAX: usize = 8388608;
fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid request or gateway response",
    )
}
impl<T: Transport> Client<T> {
    pub fn challenge(&self) -> io::Result<String> {
        let raw = self.0.post("/v1/challenge", b"{}")?;
        if raw.len() > 512 {
            return Err(invalid());
        }
        let result: Value = serde_json::from_slice(&raw)?;
        let nonce = result["nonce"].as_str().ok_or_else(invalid)?;
        if nonce.len() != 48 || !nonce.bytes().all(|c| c.is_ascii_hexdigit()) {
            return Err(invalid());
        }
        Ok(nonce.to_string())
    }
    pub fn call(&self, method: &str, params: Value, auth: &Login) -> io::Result<Value> {
        if !matches!(
            method,
            "search" | "trace" | "timeline" | "notes" | "tasks" | "note"
        ) || !params.is_object()
        {
            return Err(invalid());
        }
        let mut payload = json!({"password":auth.password,"params":params});
        if let Some(x) = auth.assertion {
            payload["assertion"] = json!(x)
        }
        if let Some(x) = auth.nonce {
            payload["nonce"] = json!(x)
        }
        let data = serde_json::to_vec(&payload)?;
        if data.len() > 65536 {
            return Err(invalid());
        }
        let raw = self.0.post(&format!("/v1/{method}"), &data)?;
        if raw.len() > MAX {
            return Err(invalid());
        }
        let mut response: Value = serde_json::from_slice(&raw)?;
        response
            .get_mut("result")
            .map(Value::take)
            .ok_or_else(invalid)
    }
}

/// An explicitly provisioned curl binary, TLS roots and client identity.
/// The request body is written via stdin. The transport never follows redirects.
pub struct Curl {
    pub executable: PathBuf,
    pub host: String,
    pub port: u16,
    pub ca: PathBuf,
    pub cert: PathBuf,
    pub key: PathBuf,
}
impl Transport for Curl {
    fn post(&self, path: &str, body: &[u8]) -> io::Result<Vec<u8>> {
        if !self.executable.is_absolute()
            || self.host.is_empty()
            || !self
                .host
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'.')
            || !matches!(
                path,
                "/v1/search"
                    | "/v1/trace"
                    | "/v1/timeline"
                    | "/v1/notes"
                    | "/v1/tasks"
                    | "/v1/note"
                    | "/v1/challenge"
            )
            || body.len() > 65536
        {
            return Err(invalid());
        }
        let mut child = Command::new(&self.executable)
            .args([
                "-q",
                "--silent",
                "--fail",
                "--proto",
                "=https",
                "--noproxy",
                "*",
                "--max-time",
                "150",
                "--cacert",
            ])
            .arg(&self.ca)
            .arg("--cert")
            .arg(&self.cert)
            .arg("--key")
            .arg(&self.key)
            .args([
                "--header",
                "Content-Type: application/json",
                "--data-binary",
                "@-",
                "--write-out",
                "%{http_code}",
                "--url",
            ])
            .arg(format!("https://{}:{}{}", self.host, self.port, path))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let written = child.stdin.take().unwrap().write_all(body);
        let mut raw = vec![];
        let r = child
            .stdout
            .take()
            .unwrap()
            .take((MAX + 4) as u64)
            .read_to_end(&mut raw);
        let status = child.wait()?;
        written?;
        r?;
        if !status.success() || !raw.ends_with(b"200") || raw.len() > MAX + 3 {
            return Err(invalid());
        }
        raw.truncate(raw.len() - 3);
        Ok(raw)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Offline;
    impl Transport for Offline {
        fn post(&self, path: &str, body: &[u8]) -> io::Result<Vec<u8>> {
            assert_eq!(path, "/v1/search");
            assert_eq!(serde_json::from_slice::<Value>(body)?["params"]["limit"], 3);
            Ok(br#"{"result":{"total":5}}"#.to_vec())
        }
    }
    #[test]
    fn limit() {
        let c = Client(Offline);
        let auth = Login {
            password: "synthetic",
            assertion: None,
            nonce: None,
        };
        assert_eq!(
            c.call("search", json!({"limit":3}), &auth).unwrap()["total"],
            5
        );
        assert!(c.call("remove", json!({}), &auth).is_err());
    }
}
