use flate2::{Compression, write::GzEncoder};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Write,
    path::Path,
    process::{Command, Output},
};

fn run(directory: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_xtask"))
        .current_dir(directory)
        .args(args)
        .output()
        .unwrap()
}

fn sha(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn write_feed(path: &Path, duplicate: bool) -> String {
    let stops =
        b"stop_id,location_type,parent_station\r\nstation,1,\r\nB,0,station\r\nA,2,station\r\n";
    let mut entries: Vec<(&str, &[u8])> = vec![
        ("stops.txt", stops),
        ("facilities.txt", b"facility_id\nLift\n"),
        ("pathways.txt", b"pathway_id,from_stop_id,to_stop_id,facility_id,pathway_mode,is_bidirectional\nP,A,B,Lift,5,1\n"),
    ];
    if duplicate {
        entries.push(("stops.txt", stops));
    }
    let mut bytes = Vec::new();
    let mut archive = rawzip::ZipArchiveWriter::new(&mut bytes);
    for (name, contents) in entries {
        let (mut file, config) = archive.new_file(name).start().unwrap();
        let mut writer = config.wrap(&mut file);
        writer.write_all(contents).unwrap();
        let (_, descriptor) = writer.finish().unwrap();
        file.finish(descriptor).unwrap();
    }
    archive.finish().unwrap();
    fs::write(path, &bytes).unwrap();
    sha(&bytes)
}

#[test]
fn gtfs_projection_preserves_its_binary_contract_and_rejects_duplicate_tables() {
    let work = tempfile::tempdir().unwrap();
    let dir = work.path();
    let hash = write_feed(&dir.join("feed.zip"), false);
    let result = run(
        dir,
        &[
            "app",
            "prepare-gtfs",
            "feed.zip",
            &hash,
            "station",
            "station.mzp",
        ],
    );
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let graph = fs::read(dir.join("station.mzp")).unwrap();
    let mut expected = b"MZP2".to_vec();
    expected.extend(
        [2u32, 2, 1, 1, 0, 14]
            .into_iter()
            .flat_map(u32::to_le_bytes),
    );
    expected.extend_from_slice(hash.as_bytes());
    expected.extend(
        [0u32, 1, 1, 5, 0, 0, 1, 0, 1, 5, 0, 1, 0, 7, 8, 9, 13, 14]
            .into_iter()
            .flat_map(u32::to_le_bytes),
    );
    expected.extend_from_slice(b"stationABLiftP");
    assert_eq!(graph, expected);

    let hash = write_feed(&dir.join("feed.zip"), true);
    let result = run(
        dir,
        &[
            "app",
            "prepare-gtfs",
            "feed.zip",
            &hash,
            "station",
            "duplicate.mzp",
        ],
    );
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("duplicate archive entry"));
    assert!(!dir.join("duplicate.mzp").exists());
}

#[test]
fn tree_projection_sorts_relative_names_and_protects_existing_output() {
    let work = tempfile::tempdir().unwrap();
    let dir = work.path();
    let mut archive = tar::Builder::new(GzEncoder::new(Vec::new(), Compression::default()));
    for name in ["project/sub/z", "outside/a", "project/sub/a b"] {
        let contents = name.as_bytes();
        let mut header = tar::Header::new_gnu();
        header.set_size(contents.len() as u64);
        header.set_mode(0o644);
        archive.append_data(&mut header, name, contents).unwrap();
    }
    let bytes = archive.into_inner().unwrap().finish().unwrap();
    let hash = sha(&bytes);
    fs::write(dir.join("source.tar.gz"), bytes).unwrap();
    let args = [
        "app",
        "prepare-tree",
        "source.tar.gz",
        &hash,
        "project/sub",
        "approved.tsv",
    ];
    let result = run(dir, &args);
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let expected = format!(
        "tree-v1\t{hash}\n{}\t15\ta b\n{}\t13\tz\n",
        sha(b"project/sub/a b"),
        sha(b"project/sub/z")
    );
    assert_eq!(
        fs::read_to_string(dir.join("approved.tsv")).unwrap(),
        expected
    );
    assert!(!run(dir, &args).status.success());
    assert_eq!(
        fs::read_to_string(dir.join("approved.tsv")).unwrap(),
        expected
    );
}

#[test]
fn tree_projection_admits_large_leaves_only_when_requested() {
    let work = tempfile::tempdir().unwrap();
    let dir = work.path();
    let mut contents = vec![b'a'; 128 * 1024];
    contents.push(b'z');
    let mut archive = tar::Builder::new(GzEncoder::new(Vec::new(), Compression::default()));
    let mut header = tar::Header::new_gnu();
    header.set_size(contents.len() as u64);
    header.set_mode(0o644);
    archive
        .append_data(&mut header, "project/leaf", &*contents)
        .unwrap();
    let bytes = archive.into_inner().unwrap().finish().unwrap();
    let approval = sha(&bytes);
    fs::write(dir.join("source.tar.gz"), bytes).unwrap();

    let args = [
        "app",
        "prepare-tree",
        "source.tar.gz",
        &approval,
        "project",
        "manifest.tsv",
    ];
    assert!(!run(dir, &args).status.success());
    assert!(!dir.join("manifest.tsv").exists());

    let mut large = args.to_vec();
    large.extend(["--profile", "large"]);
    let result = run(dir, &large);
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    assert_eq!(
        fs::read_to_string(dir.join("manifest.tsv")).unwrap(),
        format!("tree-v1\t{approval}\n{}\t131073\tleaf\n", sha(&contents))
    );
}
