"""Plant defects in a copy of the SCRAM sources. The proofs must reject each one."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]

# Each edit starts from the original source. Only one with no function should build.
CASES = [
    ("messages", None, "nonce.len() <= client.len()", "client.len() >= nonce.len()"),
    ("base64", "encode64", "symbol(*b % 16 * 4), b'='", "symbol(*b % 16 * 4), b'A'"),
    ("base64", "decode64", "|| b % 16 != 0 ", ""),
    ("base64", "decode64", "|| c % 4 != 0 ", ""),
    ("base64", "decode64", "!tail.is_empty() || *fourth", "*fourth"),
    ("base64", "digit64", "b'/' => Ok(63)", "b'/' | b'_' => Ok(63)"),
    ("messages", "printable", "byte > 0x7e { return false; }\n    }\n    true\n}\n\n#[total]\npub(crate) fn validate",
        "byte > 0x7f { return false; }\n    }\n    true\n}\n\n#[total]\npub(crate) fn validate"),
    ("messages", "validate_credentials", "password.is_empty() || ", ""),
    ("messages", "mechanism_offered", "            if found { return Err(Error::Protocol); }\n", ""),
    ("messages", "mechanism_offered", "if !after.is_empty() { return Err(Error::Protocol); }", ""),
    ("messages", "nonce_valid", " || byte == b','", ""),
    ("messages", "first_bare", "b'=' => out.extend_from_bytes(b\"=3D\"),", ""),
    ("messages", "iterations", "bytes.starts_with(b\"0\") || ", ""),
    ("messages", "iterations", "if number < MIN_ITERATIONS { return Err(Error::AuthenticationFailed); }", ""),
    ("messages", "challenge", "!rest.is_empty() || ", ""),
    ("messages", "challenge", "nonce.len() <= client.len()", "nonce.len() < client.len()"),
    ("messages", "challenge", "|| !nonce.starts_with(client) ", ""),
    ("messages", "challenge", " || salt.len() < MIN_SALT", ""),
    ("messages", "auth_message", "out.extend_from_bytes(challenge);", "out.extend_from_bytes(first);"),
    ("messages", "mask", "key[i] ^= signature[i];", "key[i] |= signature[i];"),
    ("scram", "next_stage", "(Stage::ServerFirst, 11)", "(Stage::ServerFirst, 11 | 12)"),
    ("scram", "next_stage", " if message.is_empty()", ""),
    ("scram", "impl-Scram-a-advance", "self.server_final(message)?; AuthResponse::AwaitNext",
        "self.server_final(message)?; AuthResponse::Complete"),
    ("scram", "impl-Scram-a-advance", "self.server_final(message)?; ", ""),
    ("scram", "impl-Scram-a-advance", "self.stage = next;", "self.stage = Stage::Done;"),
]


def check(work, module, function):
    run = subprocess.run(
        ["bazel", "build", "--color=no", "--sandbox_default_allow_network=false",
         "--override_module=rattle=" + os.environ["RATTLE_WORKSPACE"],
         "--@fang_openssl_backend//:mode=" + os.environ["PROVIDER"], "//:fang_postgres_secure"],
        cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    if function is None:
        if run.returncode == 0:
            print("Accepted")
            return
    elif run.returncode == 0:
        raise SystemExit(f"Accepted the defect in {module}-{function}")
    elif run.returncode == 1:
        # Every error has to be this function's failed proof.
        expected = f"error: `{module}-{function}` has goals that its tactic doesn't prove"
        errors = re.findall(r"^error: .*", run.stdout, re.MULTILINE)
        failures = [line for line in run.stdout.splitlines()
                    if line.startswith("ERROR: ") and line != "ERROR: Build did NOT complete successfully"]
        if (errors and set(errors) == {expected} and failures
                and all("error executing RattleTheorem command" in line for line in failures)):
            print("Rejected")
            return
    print(run.stdout)
    raise SystemExit("Unexpected build failure")


def main():
    # A sibling directory keeps the module file's relative overrides.
    with tempfile.TemporaryDirectory(dir=PACKAGE.parent) as directory:
        work = Path(directory)
        for name in (".bazelrc", ".bazelversion", "BUILD.bazel", "MODULE.bazel"):
            shutil.copyfile(PACKAGE / name, work / name)
        for name in ("src", "specs", "proofs", "tests"):
            shutil.copytree(PACKAGE / name, work / name)
        for module, function, before, after in CASES:
            source = work / f"src/{module}.rt"
            original = source.read_text()
            if original.count(before) != 1:
                raise SystemExit(f"Expected one occurrence of {before!r} in {module}.rt")
            print(f"{module}-{function or 'control'}: {before!r} -> {after!r}", flush=True)
            source.write_text(original.replace(before, after))
            check(work, module, function)
            source.write_text(original)
        print("The original source", flush=True)
        check(work, "", None)


if __name__ == "__main__":
    main()
