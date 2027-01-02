#!/usr/bin/env bash
# Install the pinned .NET SDK with its runtime into an empty directory, without a change to the system.
set -euo pipefail
target=${1:?usage: install-sdk.sh DIRECTORY}
cd "$(dirname "${BASH_SOURCE[0]}")"
read -r _ archive < SHA512SUMS
version=$(python3 -I -c 'import json; print(json.load(open("global.json"))["sdk"]["version"])')
test "$archive" = "dotnet-sdk-$version-linux-x64.tar.gz"
download=$(mktemp -d)
trap 'rm -rf "$download"' EXIT
curl --fail --silent --show-error --location --retry 3 \
  "https://builds.dotnet.microsoft.com/dotnet/Sdk/$version/$archive" --output "$download/$archive"
cp SHA512SUMS "$download"
(cd "$download" && sha512sum --check --strict SHA512SUMS)
mkdir "$target"
tar -xzf "$download/$archive" -C "$target"
