#!/bin/sh
# Sign the worker release. Run after EVERY change to fol_mac_worker.py, before
# committing; the Mac installs only a script whose signature verifies against
# release_pubkey.pem (and whose VERSION is higher than the one it runs).
# The private key lives only on the developer Mac — never in the repo or on the server.
set -e
cd "$(dirname "$0")"
KEY="${FOL_RELEASE_KEY:-$HOME/.config/fol-mac-worker/release_signing_key.pem}"
/usr/bin/openssl dgst -sha256 -sign "$KEY" -out fol_mac_worker.py.sig fol_mac_worker.py
/usr/bin/openssl dgst -sha256 -verify release_pubkey.pem -signature fol_mac_worker.py.sig fol_mac_worker.py
grep -m1 '^VERSION = ' fol_mac_worker.py
