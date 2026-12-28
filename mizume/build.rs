use std::{
    env, fs, io,
    path::{Path, PathBuf},
};

fn main() -> io::Result<()> {
    let reference = Path::new(env!("CARGO_MANIFEST_DIR")).join("../docs/reference");
    println!("cargo:rerun-if-changed={}", reference.display());
    let mut documents = Vec::new();
    for entry in fs::read_dir(reference)? {
        let entry = entry?;
        if entry.file_type()?.is_file() && entry.path().extension().is_some_and(|ext| ext == "md") {
            documents.push(entry.path());
        }
    }
    if !documents
        .iter()
        .any(|path| path.file_name().is_some_and(|name| name == "NODES.md"))
    {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "SPG node reference is missing",
        ));
    }
    documents.sort_unstable();
    let mut sources = String::from("const SOURCES: &[(&str, &str)] = &[\n");
    for document in documents {
        let name = document
            .file_name()
            .and_then(|name| name.to_str())
            .expect("reference filename");
        let path = document.to_str().expect("reference path");
        sources.push_str(&format!("    ({name:?}, include_str!({path:?})),\n"));
    }
    sources.push_str("];\n");
    let output = PathBuf::from(env::var_os("OUT_DIR").expect("Cargo output directory"));
    fs::write(output.join("references.rs"), sources)
}
