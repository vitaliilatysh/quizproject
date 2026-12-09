"""A cosign-verified image may reference only its equivalent released code."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import verify_release
from release_candidate import Unavailable
from test_release_candidate import BASE, FINAL, HEAD, REPO, SOURCE, TREE, GithubFixture

DIGEST = "sha256:" + "1" * 64


def signature(**annotations):
    return {"critical": {"image": {"docker-manifest-digest": DIGEST}}, "optional": annotations}


class ImageReleaseLinkTest(unittest.TestCase):
    def setUp(self):
        self.fixture = GithubFixture()
        self.fixture.data[f"compare/{FINAL}...master"] = {"status": "identical"}
        self.signatures = [signature(release_sha=FINAL, source_sha=SOURCE, source_tree=TREE)]

    def resolve(self, signatures=None, source=SOURCE, digest=DIGEST):
        return verify_release.image_release(REPO, "master", source, digest,
                                            self.signatures if signatures is None else signatures,
                                            fetch=self.fixture.fetch)

    def test_verified_candidate_link_selects_the_final_release_sha(self):
        for status in ("identical", "ahead"):
            with self.subTest(status=status):
                self.fixture.data[f"compare/{FINAL}...master"]["status"] = status
                self.assertEqual(FINAL, self.resolve())

    def test_legacy_signatures_keep_the_old_exact_source_gate(self):
        self.assertEqual(SOURCE, self.resolve([signature(Issuer="trusted")]))
        self.assertEqual([], self.fixture.calls)

    def test_full_build_link_can_use_the_same_source_and_release_commit(self):
        signed = [signature(release_sha=FINAL, source_sha=FINAL, source_tree=TREE)]
        self.assertEqual(FINAL, self.resolve(signed, source=FINAL))

    def test_unrelated_invalid_partial_and_ambiguous_signatures_are_rejected(self):
        wrong_digest = signature()
        wrong_digest["critical"]["image"]["docker-manifest-digest"] = "sha256:" + "2" * 64
        cases = [[], {}, [wrong_digest], [signature(release_sha=FINAL, source_sha=HEAD, source_tree=TREE)],
                 [signature(source_sha=SOURCE)], [signature(release_sha="main", source_sha=SOURCE, source_tree=TREE)],
                 self.signatures + [signature(release_sha=BASE, source_sha=SOURCE, source_tree=TREE)]]
        for signed in cases:
            with self.subTest(signed=signed), self.assertRaises(Unavailable):
                self.resolve(signed)
        with self.assertRaises(Unavailable):
            self.resolve(digest="invalid")

    def test_a_different_tree_or_unmerged_release_cannot_authorize_the_image(self):
        for target in (SOURCE, FINAL):
            fixture = GithubFixture()
            fixture.data[f"compare/{FINAL}...master"] = {"status": "identical"}
            fixture.data[f"commits/{target}"]["commit"]["tree"]["sha"] = "9" * 40
            with self.subTest(target=target), self.assertRaises(Unavailable):
                verify_release.image_release(REPO, "master", SOURCE, DIGEST, self.signatures,
                                             fetch=fixture.fetch)
        for status in ("diverged", "behind"):
            self.fixture.data[f"compare/{FINAL}...master"]["status"] = status
            with self.subTest(status=status), self.assertRaises(Unavailable):
                self.resolve()

    def test_cli_passes_the_verified_release_and_manifest_shas_to_the_existing_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verified-signatures.json"
            path.write_text(json.dumps(self.signatures))
            args = ["verify_release.py", "--repo", REPO, "--branch", "master", "--sha", HEAD,
                    "--workflow", "ci.yml", "--image-sha", SOURCE, "--image-digest", DIGEST]
            with mock.patch("sys.argv", args), \
                    mock.patch.dict(os.environ, {"RUNNER_TEMP": directory}), \
                    mock.patch.object(verify_release, "image_release", return_value=FINAL) as linked, \
                    mock.patch.object(verify_release, "verify") as verified:
                verify_release.main()
            linked.assert_called_once_with(REPO, "master", SOURCE, DIGEST, self.signatures)
            verified.assert_called_once_with(REPO, [HEAD, FINAL], "master", ["ci.yml"], 300)

    def test_verified_signature_file_cannot_be_missing_or_redirected(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict(os.environ, {"RUNNER_TEMP": directory}):
            path = Path(directory) / "verified-signatures.json"
            with self.assertRaises(FileNotFoundError):
                verify_release.verified_signatures()
            other = Path(directory) / "unverified.json"
            other.write_text(json.dumps(self.signatures))
            path.symlink_to(other)
            with self.assertRaises(OSError):
                verify_release.verified_signatures()
            path.unlink()
            os.mkfifo(path)
            with self.assertRaises(Unavailable):
                verify_release.verified_signatures()
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(other)}), self.assertRaises(Unavailable):
                verify_release.verified_signatures()

    def test_partial_image_arguments_are_rejected(self):
        for option, value in (("--image-sha", SOURCE), ("--image-digest", DIGEST), ("--signatures", "file")):
            args = ["verify_release.py", "--repo", REPO, "--branch", "master", "--sha", FINAL,
                    "--workflow", "ci.yml", option, value]
            with mock.patch("sys.argv", args), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                verify_release.main()


if __name__ == "__main__":
    unittest.main()
