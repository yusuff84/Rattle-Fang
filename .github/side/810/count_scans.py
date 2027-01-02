"""Add a counter of logically scanned source bytes to the profile, and print it from the probe."""
from pathlib import Path

profile = Path("../fang-sqlx-profile/src/lib.rt")
text = profile.read_text()
for old, new in (
    ("mod policy;\n", "mod policy;\nuse std::sync::atomic::{AtomicUsize, Ordering};\n"
     "pub static SCANS: AtomicUsize = AtomicUsize::new(0);\npub static SCANNED: AtomicUsize = AtomicUsize::new(0);\n"),
    ("        let source = migration.source;\n", "        let source = migration.source;\n"
     "        SCANS.fetch_add(2, Ordering::Relaxed);\n        SCANNED.fetch_add(2 * source.len(), Ordering::Relaxed);\n"),
    ("            // Each exact span must itself be valid", "            SCANNED.fetch_add(span.end - span.start, Ordering::Relaxed);\n"
     "            // Each exact span must itself be valid"),
):
    assert text.count(old) == 1, old
    text = text.replace(old, new)
profile.write_text(text)
build = Path("../fang-sqlx-profile/BUILD.bazel")
text = build.read_text()
assert text.count('    name = "fang_sqlx_profile",\n') == 1
build.write_text(text.replace('    name = "fang_sqlx_profile",\n', '    name = "fang_sqlx_profile",\n    const_eval = True,\n'))
probe = Path("tests/probe.rt")
text = probe.read_text()
for old, new in (
    ("        let start = Instant::now();\n        let plan =", "        fang_sqlx_profile::SCANS.store(0, std::sync::atomic::Ordering::Relaxed);\n"
     "        fang_sqlx_profile::SCANNED.store(0, std::sync::atomic::Ordering::Relaxed);\n        let start = Instant::now();\n        let plan ="),
    ("        if round == 0 { continue; }\n", "        if round == 0 { println!(\"files {} spans {} bytes {} pending {}: whole-source scans {} scanned bytes {}\", files, spans, size, pending,\n"
     "            fang_sqlx_profile::SCANS.load(std::sync::atomic::Ordering::Relaxed), fang_sqlx_profile::SCANNED.load(std::sync::atomic::Ordering::Relaxed)); continue; }\n"),
):
    assert text.count(old) == 1, old
    text = text.replace(old, new)
probe.write_text(text)
