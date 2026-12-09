#!/usr/bin/env bash
set -euo pipefail

mode="${1:?Expected validate or publish}"
[[ "$mode" == validate || "$mode" == publish ]]
[[ "${IMAGE_DIGEST:?}" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "${SOURCE_SHA:?}" =~ ^[a-f0-9]{40}$ ]]
release_sha="${RELEASE_SHA:-$SOURCE_SHA}"
[[ "$release_sha" =~ ^[a-f0-9]{40}$ ]]
archive="oci-archive:${RUNNER_TEMP:?}/release-image/release-image.tar"
manifest="$RUNNER_TEMP/release-image-manifest.json"
copied_digest="$RUNNER_TEMP/release-image-copied.digest"

if [[ "$mode" == publish ]]; then
  [[ "${GITHUB_REF:?}" == refs/heads/master ]]
  [[ "${GITHUB_EVENT_NAME:?}" == push || "$GITHUB_EVENT_NAME" == workflow_dispatch ]]
  [[ "${IMAGE_NAME:?}" == "ghcr.io/${GITHUB_REPOSITORY:?}" ]]
fi

skopeo inspect --raw "$archive" > "$manifest"
read -r actual_digest _ < <(sha256sum "$manifest")
[[ "sha256:$actual_digest" == "$IMAGE_DIGEST" ]]
jq --exit-status '
  .mediaType == "application/vnd.oci.image.index.v1+json"
  and ([.manifests[] | select(.platform.os == "linux") | .platform.architecture] | sort) == ["amd64", "arm64"]
  and ([.manifests[] | select(.annotations["vnd.docker.reference.type"] == "attestation-manifest")] | length) == 2
' "$manifest" > /dev/null
for architecture in amd64 arm64; do
  skopeo inspect --config --override-os linux --override-arch "$architecture" "$archive" \
    | jq --exit-status --arg sha "$SOURCE_SHA" '.config.Labels["org.opencontainers.image.revision"] == $sha' > /dev/null
done

if [[ "$mode" == validate ]]; then
  destination="oci:$RUNNER_TEMP/release-image-validated:release"
  skopeo copy --all --preserve-digests --digestfile "$copied_digest" "$archive" "$destination"
else
  authfile="${DOCKER_CONFIG:-$HOME/.docker}/config.json"
  skopeo copy --all --preserve-digests --authfile "$authfile" --digestfile "$copied_digest" \
    "$archive" "docker://$IMAGE_NAME:sha-$release_sha"
fi
[[ "$(cat "$copied_digest")" == "$IMAGE_DIGEST" ]]

if [[ "$mode" == publish ]]; then
  skopeo copy --all --preserve-digests --authfile "$authfile" --digestfile "$copied_digest" \
    "docker://$IMAGE_NAME@$IMAGE_DIGEST" "docker://$IMAGE_NAME:master"
  [[ "$(cat "$copied_digest")" == "$IMAGE_DIGEST" ]]
fi
