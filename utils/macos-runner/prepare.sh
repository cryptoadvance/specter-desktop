#!/bin/bash
# Guest only. Never register the base image.
set -euo pipefail
[[ $(uname -sm) == 'Darwin arm64' && $EUID != 0 && -n ${HOME:-} ]] || exit 1
umask 077
mkdir "$HOME/specter-runner"
cd "$HOME/specter-runner"
version=2.339.1
sha=7858ee3f0b31047857e4d2a5ab1858ac57dc585152033cc3c806434376826962
curl -fsSL --proto '=https' --retry 2 -o runner.tar.gz \
  "https://github.com/actions/runner/releases/download/v$version/actions-runner-osx-arm64-$version.tar.gz"
printf '%s  runner.tar.gz\n' "$sha" | shasum -a 256 -c -
tar -xzf runner.tar.gz
rm runner.tar.gz
export PATH="/opt/homebrew/opt/node@22/bin:/opt/homebrew/bin:$PATH"
bash ./env.sh
./bin/Runner.Listener --version
