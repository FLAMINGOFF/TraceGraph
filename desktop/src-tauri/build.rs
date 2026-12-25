fn main() {
    println!(
        "cargo:rustc-env=TG_HOST={}",
        std::env::var("TARGET").unwrap()
    );
    tauri_build::build()
}
