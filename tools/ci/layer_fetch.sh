#!/usr/bin/env bash
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# layer_fetch.sh OWNER/IMAGE TAG [list] -- unpack a published build layer (one layer, a tar with build/) from ghcr.io into the
# current directory while it is downloaded; the digest is checked at the end. `list` only prints the names.
# build/mmpcache stays out: a layer made before 2027 can carry two million entries of it that no other checkout can use.
# Not 0 = nothing usable here (no such image, more than one layer, a broken download): a build/ begun by it is taken away.
set -u -o pipefail
repo=$1 tag=$2 mode=${3:-}
had=; [ -e build ] && [ -n "$(ls -A build 2>/dev/null)" ] && had=1
[ -z "$had" ] || [ -n "$mode" ] || { echo "layer_fetch: build/ is not empty"; exit 1; }
api=https://ghcr.io/v2/$repo
token=$(curl -fsS --retry 3 "https://ghcr.io/token?scope=repository:$repo:pull" | sed -n 's/.*"token" *: *"\([^"]*\)".*/\1/p') && [ -n "$token" ] || exit 1
manifest=$(curl -fsSL --retry 3 -H "Authorization: Bearer $token" -H "Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json" "$api/manifests/$tag") || exit 1
# the digests behind "layers"; the one before it is the image's configuration
layers=$(printf '%s' "$manifest" | tr -d '\n' | sed -n 's/.*"layers"//p' | grep -o 'sha256:[0-9a-f]\{64\}')
[ "$(printf '%s\n' "$layers" | grep -c .)" = 1 ] || { echo "layer_fetch: not an image of one layer"; exit 1; }
sum=$(mktemp)
if [ -n "$mode" ]; then unpack() { tar -tzf -; }; else unpack() { tar --exclude=build/mmpcache -xzf -; }; fi
if curl -fsSL -H "Authorization: Bearer $token" "$api/blobs/$layers" | tee >(sha256sum | cut -d' ' -f1 > "$sum") | unpack; then
	for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$sum" ] && break; sleep 1; done
	if [ "sha256:$(cat "$sum")" = "$layers" ]; then rm -f "$sum"; exit 0; fi
	echo "layer_fetch: the digest is not the published one"
fi
rm -f "$sum"
[ -n "$mode" ] || { rm -rf build; mkdir build; }
exit 1
