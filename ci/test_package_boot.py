import os
import struct
import unittest
from unittest.mock import patch

import package_boot as pb


def synthetic_header(kernel_size=12345):
    header = bytearray(4096)
    header[:8] = b"ANDROID!"
    struct.pack_into("<I", header, 8, kernel_size)
    struct.pack_into("<I", header, 20, pb.HEADER_SIZE)
    struct.pack_into("<I", header, 40, 4)
    return header


class BannerTests(unittest.TestCase):
    def test_kernel_release_extracted_from_banner(self):
        image = b"\x00" * 64 + b"Linux version 6.12.97-android16-6-g0123abcd (builder@host) (clang) #1\n"
        release = pb.extract_kernel_release(image)
        self.assertTrue(release.startswith("6.12.97-android16-6-"))

    def test_non_612_banner_rejected(self):
        image = b"Linux version 6.6.89-android15-8-g3acf9f2b0ad0-4k (builder@host)\n"
        with self.assertRaisesRegex(ValueError, "Unexpected kernel release"):
            pb.extract_kernel_release(image)

    def test_missing_banner_rejected(self):
        with self.assertRaisesRegex(ValueError, "banner not found"):
            pb.extract_kernel_release(b"no banner here")


class HeaderTests(unittest.TestCase):
    def test_compact_v4_header_layout_accepted(self):
        pb.check_boot_header(bytes(synthetic_header()), 12345)

    def test_v3_v4_field_mutations_rejected(self):
        mutations = []
        for offset, value in ((8, 999), (12, 1), (16, 1), (20, 1648), (24, 1), (36, 4096), (40, 3), (1580, 4096)):
            header = synthetic_header()
            struct.pack_into("<I", header, offset, value)
            mutations.append(header)
        header = synthetic_header()
        header[100] = 1
        mutations.append(header)
        for index, mutated in enumerate(mutations):
            with self.subTest(index=index), self.assertRaises(ValueError):
                pb.check_boot_header(bytes(mutated), 12345)


class ToolPinTests(unittest.TestCase):
    def test_vendored_tools_match_pinned_hashes(self):
        for name, expected in pb.TOOL_HASHES.items():
            with self.subTest(name=name):
                self.assertEqual(pb.file_hash(pb.PACKAGING / name), expected)

    def test_footer_props_shape(self):
        self.assertEqual(len(pb.FOOTER_PROPS), 3)
        self.assertTrue(any(prop.startswith("com.android.build.boot.fingerprint:")
                            for prop in pb.FOOTER_PROPS))
        self.assertTrue(any(prop.startswith("com.android.build.boot.os_version:")
                            for prop in pb.FOOTER_PROPS))


class CiGuardTests(unittest.TestCase):
    def test_local_packaging_rejected(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=True):
            with self.assertRaisesRegex(ValueError, "only in GitHub Actions"):
                pb.require_ci()

    def test_ci_packaging_allowed(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True):
            pb.require_ci()


if __name__ == "__main__":
    unittest.main()
