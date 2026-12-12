import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import bsp_ci as ci


BUILD_BAZEL_FIXTURE = '''load("//build/bazel_mgk_rules:mgk.bzl", "define_mgk")

mgk_kmi_symbol_list = "//kernel-6.6:android/abi_gki_aarch64_mtk"

# mgk_64_k66
load("//kernel_device_modules-6.6:kernel/kleaf/mgk_64.bzl", "mgk_64_defconfig")

define_mgk(
    name = "mgk_64_k66",
    symbol_list = mgk_kmi_symbol_list,
    dtb_files = ["mediatek/klee.dtb", "mediatek/xiaomi_mt6899_common.dtb"],
)
'''

MGK64_FIXTURE = '''mgk_64_kleaf_modules = [
    "//vendor/mediatek/kernel_modules/sched_cus:sched_cus",
    "//vendor/mediatek/kernel_modules/sched_int:sched_int",
    "//vendor/mediatek/kernel_modules/task_turbo_cus:task_turbo_cus",
    "//vendor/mediatek/kernel_modules/task_turbo_int:task_turbo_int",
    "//vendor/mediatek/kernel_modules/fpsgo_cus:fpsgo_cus",
    "//vendor/mediatek/kernel_modules/fpsgo_int:fpsgo_int",
    "//vendor/mediatek/kernel_modules/connectivity/conninfra:conninfra",
]
mgk_64_kleaf_eng_modules = []
mgk_64_kleaf_userdebug_modules = []
mgk_64_kleaf_user_modules = []
mgk_64_device_modules = [
    "drivers/misc/mediatek/task_turbo/task_turbo.ko",
    "drivers/misc/mediatek/performance/fpsgo_v3/mtk_fpsgo.ko",
    "fs/pstore/pstore_blk.ko",
]
mgk_64_device_eng_modules = []
mgk_64_device_userdebug_modules = []
mgk_64_device_user_modules = []
mgk_64_common_modules = ["fs/pstore/pstore_blk.ko"]
mgk_64_common_eng_modules = []
mgk_64_common_userdebug_modules = []
mgk_64_common_user_modules = []
'''

BUILD_CONFIG_FIXTURE = '''DEVICE_MODULES_DIR="kernel_device_modules-6.6"
MAKE_GOALS="$MAKE_GOALS
modules
dtbs
"
FILES="
${DEVICE_MODULES_REL_DIR}/arch/arm64/boot/dts/mediatek/klee.dtb
"
'''


class ManifestTests(unittest.TestCase):
    def test_bsp_manifest_matches_expected_pins(self):
        projects = ci.validate_manifest(ci.BSP_MANIFEST_PATH.read_bytes())
        self.assertEqual(len(projects), 32)
        self.assertIn("common", projects)
        self.assertNotIn("kernel-6.6", projects)
        for path, revision in ci.EXPECTED_PINS.items():
            self.assertEqual(projects[path]["revision"], revision)

    def test_donor_pin_mutation_rejected(self):
        body = ci.BSP_MANIFEST_PATH.read_text(encoding="utf-8").replace(
            ci.EXPECTED_PINS["kernel_device_modules-6.6"], "a" * 40)
        with self.assertRaisesRegex(ValueError, "BSP pin mismatch"):
            ci.validate_manifest(body.encode())

    def test_project_removal_rejected(self):
        body = ci.BSP_MANIFEST_PATH.read_text(encoding="utf-8").replace(
            'path="vendor/mediatek/kernel_modules"', 'path="vendor/mediatek/other_modules"')
        with self.assertRaisesRegex(ValueError, "BSP pin mismatch"):
            ci.validate_manifest(body.encode())


class PatchTests(unittest.TestCase):
    def test_build_bazel_patch(self):
        result = ci.patch_device_build_bazel(BUILD_BAZEL_FIXTURE)
        self.assertIn("symbol_list = None,", result)
        self.assertIn("dtb_files = [],", result)
        self.assertIn('name = "mtk_use_gki_unsafe_headers"', result)
        self.assertIn("ack_headers.bzl", result)
        self.assertNotIn("symbol_list = mgk_kmi_symbol_list", result)

    def test_build_bazel_patch_anchor_missing_rejected(self):
        with self.assertRaisesRegex(ValueError, "anchor not found"):
            ci.patch_device_build_bazel("package()\n")

    def test_mgk64_patch_defers_scheduler(self):
        result = ci.patch_mgk_64_bzl(MGK64_FIXTURE)
        self.assertIn(ci.DEFER_MARKER, result)
        for label in (
            "//vendor/mediatek/kernel_modules/sched_cus:sched_cus",
            "//vendor/mediatek/kernel_modules/task_turbo_cus:task_turbo_cus",
            "//vendor/mediatek/kernel_modules/fpsgo_cus:fpsgo_cus",
        ):
            self.assertIn(label, result)
        self.assertIn('"drivers/misc/mediatek/task_turbo/task_turbo.ko"', result)
        self.assertIn("def _ack612_defer_scheduler():", result)
        self.assertIn("_lst.remove(_item)", result)
        self.assertIn("mgk_64_device_modules.remove(_path)", result)
        self.assertIn("if _item in _common:", result)
        self.assertIn("_device.remove(_item)", result)
        self.assertTrue(result.rstrip().endswith("_ack612_defer_scheduler()"))

    def test_mgk64_patch_twice_rejected(self):
        once = ci.patch_mgk_64_bzl(MGK64_FIXTURE)
        with self.assertRaisesRegex(ValueError, "already applied"):
            ci.patch_mgk_64_bzl(once)

    def test_mgk64_patch_missing_label_rejected(self):
        broken = MGK64_FIXTURE.replace("sched_cus:sched_cus", "other:other")
        with self.assertRaisesRegex(ValueError, "Deferred kleaf label not present"):
            ci.patch_mgk_64_bzl(broken)

    def test_build_config_dtbs_removed(self):
        result = ci.patch_build_config(BUILD_CONFIG_FIXTURE)
        self.assertNotIn("\ndtbs\n", result)
        self.assertIn("modules\n", result)

    def test_build_command_shape(self):
        args = ci.bazel_build_args(Path("/ci/ws"))
        self.assertEqual(args[-1], ci.BUILD_TARGET)
        self.assertIn("--allow_ddk_unsafe_headers=1", args)
        self.assertTrue(any(a.startswith("--user_ddk_unsafe_headers=") for a in args))
        self.assertTrue(any(a.startswith("--repo_manifest=") for a in args))
        self.assertTrue(any(a.startswith("--repo_env=DEFCONFIG_OVERLAYS=klee.config") for a in args))
        self.assertTrue(any(a.startswith("--repo_env=SUPPORT_PLATFORM=mt6899") for a in args))
        self.assertIn("--//build/bazel_mgk_rules:kernel_version=6.6", args)
        self.assertNotIn("dtbs", " ".join(args))
        # Startup options must precede the build command (Bazel rejects
        # --output_user_root after 'build', caught by CI run 48987935447).
        self.assertLess(args.index("--host_jvm_args=-Xmx3g"), args.index("build"))
        out_root_idx = [i for i, a in enumerate(args) if a.startswith("--output_user_root=")]
        self.assertEqual(len(out_root_idx), 1)
        self.assertLess(out_root_idx[0], args.index("build"))


class PolicyTests(unittest.TestCase):
    def test_approved_policy_matches_file(self):
        self.assertEqual(ci.load_json(ci.POLICY_PATH), ci.APPROVED_POLICY)

    def test_policy_mutation_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            policy = copy.deepcopy(ci.APPROVED_POLICY)
            policy["dtb_generation"] = "allowed"
            ci.write_json(path, policy)
            with patch.object(ci, "POLICY_PATH", path):
                with self.assertRaisesRegex(PermissionError, "approved scope"):
                    ci.enforce_build_policy()

    def test_main_policy_dispatch_records_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": ci.REPOSITORY,
                   "RUNNER_TEMP": str(root)}
            with patch.dict(os.environ, env, clear=True), \
                 patch.object(ci.platform, "system", return_value="Linux"), \
                 patch.object(ci, "CHECKOUT", root), \
                 patch.object(sys, "argv", ["bsp_ci.py", "policy"]), \
                 patch.object(ci.subprocess, "Popen") as popen, \
                 patch.object(ci.subprocess, "run") as run, patch.object(ci, "urlopen") as network:
                ci.main()
            approved = ci.load_json(root / "ci-evidence-bsp/approved-build-policy.json")
            self.assertEqual(approved, ci.APPROVED_POLICY)
            self.assertEqual(ci.load_json(root / "ci-evidence-bsp/policy.json")["status"], "success")
            popen.assert_not_called()
            run.assert_not_called()
            network.assert_not_called()

    def test_local_operations_rejected(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}, clear=True):
            with self.assertRaisesRegex(ValueError, "only in GitHub Actions"):
                ci.ci_paths()


class WorkflowTests(unittest.TestCase):
    def test_workflow_ordering_and_gates(self):
        workflow = (ci.CHECKOUT / ".github/workflows/bsp-modules.yml").read_text()
        self.assertLess(workflow.index("bsp_ci.py policy"), workflow.index("apt-get update"))
        self.assertLess(workflow.index("bsp_ci.py policy"), workflow.index("bsp_ci.py bootstrap"))
        self.assertLess(workflow.index("bsp_ci.py patch"), workflow.index("bsp_ci.py build"))
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertLess(workflow.index("Upload diagnostics"), workflow.index("bsp_ci.py result"))


if __name__ == "__main__":
    unittest.main()
