import contextlib
import copy
import io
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
mgk_64_platform_device_modules = {}
mgk_64_platform_device_eng_modules = {}
mgk_64_platform_device_userdebug_modules = {}
mgk_64_platform_device_user_modules = {}
'''

MGK64_BEHAVIOR_FIXTURE = '''mgk_64_kleaf_modules = [
    "//vendor/mediatek/kernel_modules/sched_cus:sched_cus",
    "//vendor/mediatek/kernel_modules/connectivity/conninfra:conninfra",
    "//vendor/mediatek/kernel_modules/sched_cus:sched_cus",
    "//vendor/mediatek/kernel_modules/task_turbo_cus:task_turbo_cus",
    "//vendor/mediatek/kernel_modules/sched_int:sched_int",
    "//vendor/mediatek/kernel_modules/task_turbo_int:task_turbo_int",
    "//vendor/mediatek/kernel_modules/fpsgo_cus:fpsgo_cus",
    "//vendor/mediatek/kernel_modules/fpsgo_int:fpsgo_int",
]
mgk_64_kleaf_eng_modules = ["eng:eng", "eng:eng", "other:other"]
mgk_64_kleaf_userdebug_modules = ["ud:ud", "ud:ud"]
mgk_64_kleaf_user_modules = []
mgk_64_device_modules = [
    "drivers/misc/mediatek/task_turbo/task_turbo.ko",
    "x.ko",
    "fs/pstore/pstore_blk.ko",
    "x.ko",
    "drivers/misc/mediatek/performance/fpsgo_v3/mtk_fpsgo.ko",
    "y.ko",
]
mgk_64_device_eng_modules = ["b.ko", "e.ko", "e.ko",
    "drivers/misc/mediatek/performance/fpsgo_v3/mtk_fpsgo.ko"]
mgk_64_device_userdebug_modules = ["d.ko", "f.ko"]
mgk_64_device_user_modules = ["g.ko", "g.ko"]
mgk_64_common_modules = ["fs/pstore/pstore_blk.ko", "a.ko", "fs/pstore/pstore_blk.ko"]
mgk_64_common_eng_modules = ["b.ko", "fs/pstore/pstore_blk.ko", "b.ko", "c.ko"]
mgk_64_common_userdebug_modules = ["d.ko", "d.ko"]
mgk_64_common_user_modules = []
mgk_64_platform_device_modules = {
    "drivers/misc/mediatek/performance/fpsgo_v3/mtk_fpsgo.ko": "mt6899",
    "drivers/misc/mediatek/keep.ko": "mt6899",
}
mgk_64_platform_device_eng_modules = {
    "drivers/misc/mediatek/task_turbo/task_turbo.ko": "mt6899",
}
mgk_64_platform_device_userdebug_modules = {}
mgk_64_platform_device_user_modules = {}
'''

# Donor-shaped fixture with the one ACK 6.12 module that the donor also
# declares as a device module, so the cross-dedupe can be asserted.
MGK64_MODULE_OUTS_FIXTURE = MGK64_FIXTURE.replace(
    '    "fs/pstore/pstore_blk.ko",\n]',
    '    "fs/pstore/pstore_blk.ko",\n    "drivers/soc/mediatek/mtk-socinfo.ko",\n]',
)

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
        self.assertIn("def _ack612_dedupe_lists():", result)
        self.assertIn("_lst.clear()", result)
        self.assertIn("_lst.extend(_seen)", result)
        # Starlark has no `while` (run 48998742632): remove-all must be a
        # for loop over a snapshot. Python exec alone cannot catch this.
        self.assertNotIn("while ", result)
        self.assertIn("for _candidate in list(_lst):", result)
        self.assertIn("_lst.remove(_candidate)", result)
        # Deferred device paths leave every device list and every platform
        # dict, so get_real_modules_list cannot re-add them.
        self.assertIn("if _candidate == _path:", result)
        self.assertIn("if _path in _dct:", result)
        self.assertIn("_dct.pop(_path)", result)
        self.assertIn("if _item in _common:", result)
        self.assertIn("_device.remove(_item)", result)
        for name in ci.MGK64_PLATFORM_DICTS:
            self.assertIn(name, result)
        for name in ci.MGK64_ALL_LISTS:
            # Every deduped list must be referenced by the generated block.
            self.assertIn(name, result)
        self.assertTrue(result.rstrip().endswith("_ack612_defer_scheduler()"))

    def test_mgk64_patch_behavior_exec(self):
        # The generated Starlark subset is valid Python, so exec the whole
        # patched fixture and assert the final lists, not just substrings:
        # intra-list duplicates gone (order preserved), every scheduler
        # occurrence gone, device-vs-common overlap removed from device.
        namespace = {}
        exec(ci.patch_mgk_64_bzl(MGK64_BEHAVIOR_FIXTURE), namespace)
        self.assertEqual(namespace["mgk_64_kleaf_modules"],
                         ["//vendor/mediatek/kernel_modules/connectivity/conninfra:conninfra"])
        self.assertEqual(namespace["mgk_64_kleaf_eng_modules"], ["eng:eng", "other:other"])
        self.assertEqual(namespace["mgk_64_kleaf_userdebug_modules"], ["ud:ud"])
        self.assertEqual(namespace["mgk_64_kleaf_user_modules"], [])
        # Only the user list feeds the built target; the base/GKI and the
        # unbuilt variant lists must NOT be widened (they belong to other
        # kernel_builds that may not produce these .ko files).
        self.assertEqual(namespace["mgk_64_common_modules"],
                         ["fs/pstore/pstore_blk.ko", "a.ko"])
        self.assertEqual(namespace["mgk_64_common_eng_modules"],
                         ["b.ko", "fs/pstore/pstore_blk.ko", "c.ko"])
        self.assertEqual(namespace["mgk_64_common_userdebug_modules"], ["d.ko"])
        self.assertEqual(namespace["mgk_64_common_user_modules"],
                         list(ci.ACK612_EXTRA_MODULE_OUTS))
        self.assertEqual(namespace["mgk_64_device_modules"], ["x.ko", "y.ko"])
        self.assertEqual(namespace["mgk_64_device_eng_modules"], ["e.ko"])
        self.assertEqual(namespace["mgk_64_device_userdebug_modules"], ["f.ko"])
        self.assertEqual(namespace["mgk_64_device_user_modules"], ["g.ko"])
        # Deferred device paths are also gone from variant device lists
        # (fpsgo was seeded into the eng list above) and popped from the
        # platform dicts define_mgk would otherwise re-add them from.
        for name in ci.MGK64_DEVICE_LISTS:
            for path in ci.DEFERRED_DEVICE_PATHS:
                self.assertNotIn(path, namespace[name])
        self.assertEqual(namespace["mgk_64_platform_device_modules"],
                         {"drivers/misc/mediatek/keep.ko": "mt6899"})
        self.assertEqual(namespace["mgk_64_platform_device_eng_modules"], {})
        self.assertEqual(namespace["mgk_64_platform_device_userdebug_modules"], {})
        self.assertEqual(namespace["mgk_64_platform_device_user_modules"], {})
        for name in ci.MGK64_ALL_LISTS:
            values = namespace[name]
            self.assertEqual(len(values), len(set(values)), name)
        for label in ci.DEFERRED_KLEAF_LABELS:
            for name in ci.MGK64_KLEAF_LISTS:
                self.assertNotIn(label, namespace[name])

    def test_mgk64_patch_declares_ack612_kernel_module_outs_user_only(self):
        # CI run 49002419604: Kleaf built 5 modules that the 6.6-era donor
        # module_outs never listed and failed with "built but not copied" on
        # @@//kernel_device_modules-6.6:mgk_64_k66.user. Only the user list
        # feeds that target; widening the base/GKI or unbuilt variant lists
        # would risk the opposite "declared but not built" error.
        namespace = {}
        patched = ci.patch_mgk_64_bzl(MGK64_MODULE_OUTS_FIXTURE)
        exec(patched, namespace)
        for path in ci.ACK612_EXTRA_MODULE_OUTS:
            self.assertIn(path, namespace["mgk_64_common_user_modules"])
        self.assertEqual(
            namespace["mgk_64_common_user_modules"],
            list(ci.ACK612_EXTRA_MODULE_OUTS))
        for name in ("mgk_64_common_modules", "mgk_64_common_eng_modules",
                     "mgk_64_common_userdebug_modules"):
            for path in ci.ACK612_EXTRA_MODULE_OUTS:
                self.assertNotIn(path, namespace[name], name)
        for name in ci.MGK64_ALL_LISTS:
            self.assertEqual(len(namespace[name]), len(set(namespace[name])), name)
        # mtk-socinfo.ko is also a donor base device module; it must be gone
        # from every device list and platform dict, otherwise the same .ko is
        # claimed by both the kernel_build and the device kernel_module.
        for name in ci.MGK64_DEVICE_LISTS:
            self.assertNotIn(ci.ACK612_DUPLICATE_DEVICE_OUT, namespace[name], name)
        for name in ci.MGK64_PLATFORM_DICTS:
            self.assertNotIn(ci.ACK612_DUPLICATE_DEVICE_OUT, namespace[name], name)
        # No Starlark-illegal construct was introduced.
        self.assertNotIn("while ", patched)

    def test_mgk64_patch_drops_duplicate_out_from_platform_dict(self):
        # Regression: the donor could re-add a device .ko from a platform
        # dict via get_real_modules_list even after it left the device list.
        fixture = MGK64_MODULE_OUTS_FIXTURE.replace(
            "mgk_64_platform_device_modules = {}",
            'mgk_64_platform_device_modules = {"drivers/soc/mediatek/mtk-socinfo.ko": "mt6899"}')
        namespace = {}
        exec(ci.patch_mgk_64_bzl(fixture), namespace)
        self.assertNotIn(ci.ACK612_DUPLICATE_DEVICE_OUT,
                         namespace["mgk_64_platform_device_modules"])

    def test_mgk64_patch_missing_list_rejected(self):
        broken = MGK64_FIXTURE.replace("mgk_64_common_user_modules = []\n", "")
        with self.assertRaisesRegex(ValueError, "module list not defined"):
            ci.patch_mgk_64_bzl(broken)

    def test_mgk64_patch_missing_platform_dict_rejected(self):
        broken = MGK64_FIXTURE.replace("mgk_64_platform_device_user_modules = {}\n", "")
        with self.assertRaisesRegex(ValueError, "platform dict not defined"):
            ci.patch_mgk_64_bzl(broken)

    def test_mgk64_patch_twice_rejected(self):
        once = ci.patch_mgk_64_bzl(MGK64_FIXTURE)
        with self.assertRaisesRegex(ValueError, "already applied"):
            ci.patch_mgk_64_bzl(once)

    def test_mgk64_patch_missing_label_rejected(self):
        broken = MGK64_FIXTURE.replace("sched_cus:sched_cus", "other:other")
        with self.assertRaisesRegex(ValueError, "Deferred kleaf label not present"):
            ci.patch_mgk_64_bzl(broken)

    def test_kconfig_ext_mm_source_removed(self):
        fixture = 'source "$(KCONFIG_EXT_PREFIX)mm/Kconfig"\nconfig FOO\n'
        result = ci.patch_kconfig_ext(fixture)
        self.assertNotIn('source "$(KCONFIG_EXT_PREFIX)mm/Kconfig"', result)
        self.assertIn("config FOO", result)
        with self.assertRaisesRegex(ValueError, "anchor not found"):
            ci.patch_kconfig_ext("config FOO\n")

    def test_touchscreen_kconfig_synaptics_sources_removed(self):
        fixture = (
            'source "$(KCONFIG_EXT_PREFIX)drivers/input/touchscreen/synaptics_dsx_96789/Kconfig"\n'
            'source "$(KCONFIG_EXT_PREFIX)drivers/input/touchscreen/synaptics_dsx_96851/Kconfig"\n'
            'source "$(KCONFIG_EXT_PREFIX)drivers/input/touchscreen/other/Kconfig"\n')
        result = ci.patch_touchscreen_kconfig(fixture)
        self.assertNotIn("synaptics_dsx_96789/Kconfig\"", result)
        self.assertNotIn("synaptics_dsx_96851/Kconfig\"", result)
        self.assertIn("other/Kconfig", result)
        with self.assertRaisesRegex(ValueError, "anchor not found"):
            ci.patch_touchscreen_kconfig("config FOO\n")

    def test_remove_callbacks_become_void(self):
        for key, (old, new) in ci.REMOVE_VOID_SOURCE_PATCHES.items():
            self.assertEqual(ci.patch_remove_callback_void(old, key), new)
            self.assertIn("static void", new)
            self.assertNotIn("return 0;", new)
            with self.assertRaisesRegex(ValueError, "anchor not found"):
                ci.patch_remove_callback_void(old.replace("static int", "static void"), key)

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


class ModeAndCacheTests(unittest.TestCase):
    def test_graph_args_are_build_args_plus_nobuild(self):
        root = Path("/ci/ws")
        build_args = ci.bazel_build_args(root)
        graph_args = ci.bazel_build_args(root, graph_only=True)
        index = build_args.index("build")
        self.assertEqual(graph_args, build_args[:index + 1] + ["--nobuild"] + build_args[index + 1:])
        self.assertNotIn("--nobuild", build_args)
        self.assertEqual(graph_args[-1], ci.BUILD_TARGET)

    def test_bsp_mode_default_build_and_invalid(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ci.bsp_mode(), "build")
        with patch.dict(os.environ, {"BSP_MODE": "graph"}, clear=True):
            self.assertEqual(ci.bsp_mode(), "graph")
        with patch.dict(os.environ, {"BSP_MODE": "compile"}, clear=True):
            with self.assertRaisesRegex(ValueError, "Invalid BSP mode"):
                ci.bsp_mode()

    def test_cache_key_shape_stability_and_sensitivity(self):
        key = ci.cache_key()
        self.assertTrue(key.startswith(f"ack612-bsp-repo-v{ci.CACHE_KEY_VERSION}-"))
        self.assertEqual(len(key.rsplit("-", 1)[1]), 64)
        self.assertEqual(key, ci.cache_key())
        with patch.object(ci, "REPO_REVISION", "0" * 40):
            self.assertNotEqual(key, ci.cache_key())
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "bsp-manifest.xml"
            fake.write_bytes(b"<manifest/>")
            with patch.object(ci, "BSP_MANIFEST_PATH", fake):
                self.assertNotEqual(key, ci.cache_key())

    def test_cache_key_command_prints_key_without_ci_env(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(sys, "argv", ["bsp_ci.py", "cache-key"]), \
             contextlib.redirect_stdout(output):
            ci.main()
        self.assertEqual(output.getvalue().strip(), ci.cache_key())

    def test_mgk_local_repo_files_defaults_and_labels(self):
        # Donor WORKSPACE globs evaluated against the synced vendor tree:
        # no internal/*_enable marker -> customer (false); non-empty
        # msync2_frd_cus/ -> msync2_lic true. Main-repo labels canonical.
        with tempfile.TemporaryDirectory() as directory:
            vendor = Path(directory)
            msync = vendor / "kernel_modules" / "msync2_frd_cus"
            msync.mkdir(parents=True)
            (msync / "BUILD.bazel").write_text("")
            files = ci.mgk_local_repo_files(vendor)
            # Starlark booleans are capitalized; lowercase does not parse.
            self.assertIn("build_setting_default = False", files["mgk_internal"]["BUILD.bazel"])
            self.assertIn("build_setting_default = True", files["mgk_ko"]["BUILD.bazel"])
            self.assertNotIn("build_setting_default = false", files["mgk_internal"]["BUILD.bazel"])
            self.assertNotIn("build_setting_default = true", files["mgk_ko"]["BUILD.bazel"])
            self.assertIn("@@//build/bazel_mgk_rules:kernel_version_6.6",
                          files["mgk_ko"]["BUILD.bazel"])
            self.assertNotIn('"@//build/bazel_mgk_rules', files["mgk_ko"]["BUILD.bazel"])
            self.assertIn('module(name = "mgk_internal"', files["mgk_internal"]["MODULE.bazel"])
            self.assertIn('module(name = "mgk_ko"', files["mgk_ko"]["MODULE.bazel"])
            internal = vendor / "internal"
            internal.mkdir()
            (internal / "klee_enable").write_text("")
            files = ci.mgk_local_repo_files(vendor)
            self.assertIn("build_setting_default = True", files["mgk_internal"]["BUILD.bazel"])

    def test_graph_diagnostics_and_result_are_mode_aware(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ws"
            evidence = Path(directory) / "evidence"
            root.mkdir()
            evidence.mkdir()
            ci.write_json(evidence / "graph.json", {"status": "success"})
            ci.write_json(evidence / "graph-command.json", {"status": "success"})
            (evidence / "graph-command.log").write_text("ERROR: graph failed\nok\n")
            with patch.dict(os.environ, {"BSP_MODE": "graph"}, clear=True):
                ci.diagnostics(root, evidence)
                milestones = ci.load_json(evidence / "milestones.json")
                self.assertEqual(milestones["graph"], "success")
                self.assertNotIn("build", milestones)
                self.assertNotIn("collect", milestones)
                summary = (evidence / "summary.md").read_text(encoding="utf-8")
                self.assertIn("mode: graph", summary)
                self.assertIn("graph-command.log", summary)
                self.assertIn("graph failed", (evidence / "error-summary.txt").read_text())
                self.assertEqual(ci.result(None, evidence), 0)
                ci.write_json(evidence / "graph-command.json", {"status": "failed"})
                self.assertEqual(ci.result(None, evidence), 1)

    def test_result_without_command_record_is_clean_failure(self):
        # An earlier gate may fail before the graph/build step ever runs;
        # result() must report that as a clean failure, not crash.
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            with patch.dict(os.environ, {"BSP_MODE": "graph"}, clear=True):
                self.assertEqual(ci.result(None, evidence), 1)

    def test_result_command_cli_exit_zero_on_successful_build(self):
        # Separate rc=0 test: a genuinely successful build must make the
        # status helper exit cleanly; a failed one must still exit rc=1.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = root / "ci-evidence-bsp"
            evidence.mkdir()
            ci.write_json(evidence / "build-command.json", {"status": "success"})
            env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": ci.REPOSITORY,
                   "RUNNER_TEMP": str(root), "BSP_MODE": "build"}
            with patch.dict(os.environ, env, clear=True), \
                 patch.object(ci.platform, "system", return_value="Linux"), \
                 patch.object(ci, "CHECKOUT", root), \
                 patch.object(sys, "argv", ["bsp_ci.py", "result"]), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as caught:
                    ci.main()
                self.assertEqual(caught.exception.code, 0)
                self.assertIn("BSP build status: success", output.getvalue())
                ci.write_json(evidence / "build-command.json", {"status": "failed"})
                self.assertEqual(ci.result(None, evidence), 1)

    def test_build_diagnostics_stay_build_shaped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ws"
            evidence = Path(directory) / "evidence"
            root.mkdir()
            evidence.mkdir()
            ci.write_json(evidence / "build.json", {"status": "success"})
            ci.write_json(evidence / "collect.json", {"status": "success"})
            ci.write_json(evidence / "build-command.json", {"status": "success"})
            (evidence / "build-command.log").write_text("all good\n")
            with patch.dict(os.environ, {}, clear=True):
                ci.diagnostics(root, evidence)
                milestones = ci.load_json(evidence / "milestones.json")
                self.assertEqual(milestones["build"], "success")
                self.assertEqual(milestones["collect"], "success")
                self.assertNotIn("graph", milestones)
                self.assertEqual(ci.result(None, evidence), 0)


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


class DonorFixWiringTests(unittest.TestCase):
    def test_patch_runs_donor_fix_with_evidence_env(self):
        source = (ci.CHECKOUT / "ci/bsp_ci.py").read_text(encoding="utf-8")
        self.assertIn('"tools" / "fix_ack612_donor.py"', source)
        self.assertIn('"donor-fix"', source)
        self.assertIn('donor_env["ACK612_EVIDENCE_DIR"]', source)
        # Donor-fix must run after the build-graph transforms but before the
        # patch report is written, so failures abort the patch step.
        self.assertLess(source.index("device.bazelrc"),
                        source.index("donor-fix"))
        self.assertLess(source.index("donor-fix"),
                        source.index('write_json(evidence / "patch-report.json"'))
        # The donor tool must honor the evidence override (else GH/VPS runs
        # would scatter reports outside ci-evidence-bsp).
        tool = (ci.CHECKOUT / "tools/fix_ack612_donor.py").read_text(encoding="utf-8")
        self.assertIn("ACK612_EVIDENCE_DIR", tool)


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

    def test_collect_and_upload_gated_on_build_outcome_not_conclusion(self):
        # continue-on-error makes the build step show green in the UI while
        # steps.build.outcome stays 'failure'. Collect and upload must key off
        # the real outcome, and the final result step reports the failure.
        workflow = (ci.CHECKOUT / ".github/workflows/bsp-modules.yml").read_text()
        gate = "if: ${{ success() && steps.build.outcome == 'success' }}"
        self.assertEqual(workflow.count(gate), 2)
        build_block = workflow[workflow.index("Build klee customer modules (first attempt)"):
                               workflow.index("Collect built modules artifact payload")]
        self.assertIn("continue-on-error: true", build_block)
        self.assertIn("bsp_ci.py result", workflow)

    def test_workflow_graph_mode_and_checkpoint_cache(self):
        workflow = (ci.CHECKOUT / ".github/workflows/bsp-modules.yml").read_text()
        # Dispatch mode input, defaulting to the fast graph validation.
        self.assertIn("mode:", workflow)
        self.assertIn("default: graph", workflow)
        self.assertIn("${{ inputs.mode }}", workflow)
        self.assertIn("BSP_MODE=%s", workflow)
        self.assertIn("inputs.mode == 'graph'", workflow)
        self.assertIn("inputs.mode == 'build'", workflow)
        self.assertLess(workflow.index("bsp_ci.py graph"), workflow.index("bsp_ci.py build"))
        # Collect/upload stay gated on the real build step outcome.
        self.assertIn("steps.build.outcome == 'success'", workflow)
        # Checkpoint: exact helper key, restore after bootstrap and before
        # sync, save after a successful sync, both paths referenced by
        # restore + cleanup + save, pinned action, no prefix fallback keys.
        pin = "actions/cache/restore@5a3ec84eff668545956fd18022155c47e93e2684"
        save_pin = "actions/cache/save@5a3ec84eff668545956fd18022155c47e93e2684"
        self.assertIn(pin, workflow)
        self.assertIn(save_pin, workflow)
        self.assertIn("bsp_ci.py cache-key", workflow)
        self.assertIn("steps.bsp-cache-key.outputs.key", workflow)
        self.assertNotIn("restore-keys", workflow)
        self.assertLess(workflow.index("bsp_ci.py bootstrap"), workflow.index(pin))
        self.assertLess(workflow.index(pin), workflow.index("bsp_ci.py sync"))
        self.assertLess(workflow.index("bsp_ci.py sync"), workflow.index(save_pin))
        self.assertLess(workflow.index(save_pin), workflow.index("bsp_ci.py patch"))
        self.assertIn("steps.sync.outcome == 'success'", workflow)
        # A failed restore must degrade to a full sync, never skip it:
        # without continue-on-error the step failure makes the default
        # success() condition of the sync step false and kills the run.
        # The same isolation covers the key computation feeding restore,
        # and restore/save are skipped (not errored) on an empty key.
        restore_block = workflow[workflow.index("Restore Repo source checkpoint"):
                                 workflow.index("Sync immutable ACK and donor sources")]
        self.assertIn("continue-on-error: true", restore_block)
        self.assertIn("steps.bsp-cache-key.outputs.key != ''", restore_block)
        key_block = workflow[workflow.index("Compute source checkpoint key"):
                             workflow.index("Restore Repo source checkpoint")]
        self.assertIn("continue-on-error: true", key_block)
        self.assertIn("steps.bsp-cache-key.outputs.key != '' && "
                      "steps.repo-cache-restore.outputs.cache-hit", workflow)
        # A restore that fails midway may leave partial .repo state that
        # would poison sync instead of cold-cloning; it must be discarded
        # between restore and sync.
        cleanup = "Discard partial Repo checkpoint after failed restore"
        self.assertIn(cleanup, workflow)
        self.assertIn("steps.repo-cache-restore.outcome == 'failure'", workflow)
        self.assertLess(workflow.index(pin), workflow.index(cleanup))
        self.assertLess(workflow.index(cleanup), workflow.index("bsp_ci.py sync"))
        cleanup_block = workflow[workflow.index(cleanup):
                                 workflow.index("Sync immutable ACK and donor sources")]
        self.assertIn("continue-on-error: true", cleanup_block)
        self.assertIn('rm -rf -- "$KERNEL_ROOT/.repo/project-objects" '
                      '"$KERNEL_ROOT/.repo/projects"', cleanup_block)
        # Restore + cleanup + save reference each checkpoint path.
        self.assertEqual(workflow.count(".repo/project-objects"), 3)
        self.assertEqual(workflow.count(".repo/projects"), 3)
        self.assertNotIn("out_bazel", workflow)
        self.assertNotIn("bazel-bin", workflow)


if __name__ == "__main__":
    unittest.main()
