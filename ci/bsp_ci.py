import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen
import xml.etree.ElementTree as ET


HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parent
BSP_MANIFEST_PATH = CHECKOUT / "bsp-manifest.xml"
BASELINE_LOCK_PATH = HERE / "inputs.lock.json"
POLICY_PATH = HERE / "bsp-build-policy.json"
ACK_HEADERS_PATH = HERE / "bsp/ack_headers.bzl"
REPOSITORY = "KazeTheLight/klee-ack612-kernel"
REPO_REVISION = "83eb32ef8758d5f89bdc7237b7513e40cadd1409"
REPO_HASH = "34adaa763e3e87cee4d19f426d77163e21c96e6a9aa2fd74b83b1854162b33c3"
# NOTE: ACK 6.12.97 sources are placed at the legacy donor layout path
# "kernel-6.6" because the donor-era MGK rules pin below only understands
# the 6.6 layout names. This is first-attempt scaffolding; the true 6.12
# MGK API migration is a later milestone (see docs/13-bsp-static-audit.md).
EXPECTED_PINS = {
    "common": "8c858c091ead4fcade4e3b5f072d6e791484e802",
    "build/kernel": "49c23544dbfb75daa8adef329cb0d01b84d2a6ab",
    "kernel_device_modules-6.6": "c9d7eb836b5d8b268100244570eeea67e2f63060",
    "vendor/mediatek/kernel_modules": "9b1ddaa363f6d07a76e76dc30420d92ba45a581d",
    "build/bazel_mgk_rules": "4ee34fc06fe56a780401c0a5a055063097ed6773",
    "build/bazel_common_rules": "9530bee133971f25758a2e1085755200999ca1bf",
    "prebuilts/clang/host/linux-x86": "77c95e8253c2c82ffd4fee92c0ad9f5ac1e8ca04",
}
APPROVED_POLICY = {
    "schema": 1,
    "scope": "ack612-bsp-modules-first-attempt",
    "approval": "user-approved-bsp-audit-then-build-2026-12-12",
    "kernel_sources": "ack-6.12.97-at-legacy-kernel-6.6-path",
    "donor_pins": "device-c9d7eb83-vendor-9b1ddaa3-mgk-4ee34fc0",
    "scheduler_modules": "deferred-sched_cus-sched_int-task_turbo_cus-task_turbo_int-fpsgo_cus-fpsgo_int",
    "dtb_generation": "prohibited-no-dtbs-goal-or-dtb-files",
    "distribution": False,
    "image_packaging": False,
    "device_operations": "none",
}
BUILD_TARGET = "//kernel_device_modules-6.6:mgk_64_k66_customer_modules_install.user"
INSTALL_SUBPATH = Path("kernel_device_modules-6.6/mgk_64_k66_customer_modules_install.user")
DEFERRED_KLEAF_LABELS = [
    "//vendor/mediatek/kernel_modules/sched_cus:sched_cus",
    "//vendor/mediatek/kernel_modules/sched_int:sched_int",
    "//vendor/mediatek/kernel_modules/task_turbo_cus:task_turbo_cus",
    "//vendor/mediatek/kernel_modules/task_turbo_int:task_turbo_int",
    "//vendor/mediatek/kernel_modules/fpsgo_cus:fpsgo_cus",
    "//vendor/mediatek/kernel_modules/fpsgo_int:fpsgo_int",
]
DEFERRED_DEVICE_PATHS = [
    "drivers/misc/mediatek/task_turbo/task_turbo.ko",
    "drivers/misc/mediatek/performance/fpsgo_v3/mtk_fpsgo.ko",
]
DEFER_MARKER = "# ack612 BSP milestone 1: scheduler modules deferred (docs/13-bsp-static-audit.md)"
# Module lists defined in the donor mgk_64.bzl itself and consumed by
# define_mgk (one list per variant). The loaded mgk_module_* lists from
# mgk_modules.bzl are frozen across files and must never be mutated here;
# the mgk_64_common_* lists are fresh `+` sums, so mutating them in this
# file does not touch the loaded lists.
MGK64_KLEAF_LISTS = [
    "mgk_64_kleaf_modules",
    "mgk_64_kleaf_eng_modules",
    "mgk_64_kleaf_userdebug_modules",
    "mgk_64_kleaf_user_modules",
]
MGK64_COMMON_LISTS = [
    "mgk_64_common_modules",
    "mgk_64_common_eng_modules",
    "mgk_64_common_userdebug_modules",
    "mgk_64_common_user_modules",
]
MGK64_DEVICE_LISTS = [
    "mgk_64_device_modules",
    "mgk_64_device_eng_modules",
    "mgk_64_device_userdebug_modules",
    "mgk_64_device_user_modules",
]
MGK64_ALL_LISTS = MGK64_KLEAF_LISTS + MGK64_COMMON_LISTS + MGK64_DEVICE_LISTS
# Platform dicts (.ko path -> platform) defined in the donor mgk_64.bzl and
# fed to define_mgk alongside the device lists. get_real_modules_list can
# re-add a module from these dicts even when it was removed from a device
# list, so deferred device paths must be popped here too.
MGK64_PLATFORM_DICTS = [
    "mgk_64_platform_device_modules",
    "mgk_64_platform_device_eng_modules",
    "mgk_64_platform_device_userdebug_modules",
    "mgk_64_platform_device_user_modules",
]
# ACK 6.12 builds these from the common kernel source, but the 6.6-era donor
# module_outs lists never declared them. Kleaf's modules_install check failed
# with "built but not copied" for exactly these five paths in the user variant
# (CI run 49002419604, error-summary.txt).
#
# Only the user list is touched. In the pinned mgk.bzl (4ee34fc0) the failing
# target @@//kernel_device_modules-6.6:mgk_64_k66.user declares its modules
# from common_user_modules; common_modules is consumed by the GKI base
# kernel_build because build=user implies ack_build=ack. Declaring these paths
# in common_modules (or in the unbuilt eng/userdebug lists) would make Kleaf
# hunt for .ko files those builds may not produce, turning "built but not
# copied" into "declared but not built".
ACK612_EXTRA_MODULE_OUTS = [
    "drivers/firmware/arm_ffa/ffa-core.ko",
    "drivers/misc/rpmb-core.ko",
    "block/bfq.ko",
    "drivers/soc/mediatek/mtk-socinfo.ko",
    "drivers/mmc/core/mmc_block.ko",
]
# The donor also declares mtk-socinfo.ko as an in-tree device module. It has
# to be dropped from every device list/dict so the same .ko is not claimed by
# both the kernel_build implicit outs and the device kernel_module target.
# The common<->device cross-dedupe in _ack612_defer_scheduler() only sees
# common_modules, which we deliberately leave untouched, so this needs its
# own explicit removal.
ACK612_DUPLICATE_DEVICE_OUT = "drivers/soc/mediatek/mtk-socinfo.ko"
# ACK 6.12 platform_driver.remove returns void; donor sources from 6.6
# still return int. Both functions are only used as .remove callbacks
# (verified against the pinned donor files), so dropping `return 0;` is
# safe. Caught by CI run 49029026291 (20m34s into the build).
REMOVE_VOID_SOURCE_PATCHES = {
    "dramc": (
        "static int dramc_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tdramc_pdev = NULL;\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "static void dramc_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tdramc_pdev = NULL;\n"
        "}\n",
    ),
    "mt6375_auxadc": (
        "static int mt6375_auxadc_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tstruct mt6375_priv *priv = platform_get_drvdata(pdev);\n"
        "\n"
        "\tif (priv) {\n"
        "\t\tif (priv->gauge_psy)\n"
        "\t\t\tpower_supply_put(priv->gauge_psy);\n"
        "\n"
        "\t\tif (!priv->is_imix_r_unused && priv->battery_psy)\n"
        "\t\t\tpower_supply_put(priv->battery_psy);\n"
        "\t}\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "static void mt6375_auxadc_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tstruct mt6375_priv *priv = platform_get_drvdata(pdev);\n"
        "\n"
        "\tif (priv) {\n"
        "\t\tif (priv->gauge_psy)\n"
        "\t\t\tpower_supply_put(priv->gauge_psy);\n"
        "\n"
        "\t\tif (!priv->is_imix_r_unused && priv->battery_psy)\n"
        "\t\t\tpower_supply_put(priv->battery_psy);\n"
        "\t}\n"
        "}\n",
    ),
    "emicen": (
        "static int emicen_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tglobal_emi_cen = NULL;\n"
        "\n"
        "\treturn 0;\n"
        "}\n",
        "static void emicen_remove(struct platform_device *pdev)\n"
        "{\n"
        "\tglobal_emi_cen = NULL;\n"
        "}\n",
    ),
}
REMOVE_VOID_SOURCE_PATHS = {
    "drivers/memory/mediatek/dramc.c": "dramc",
    "drivers/iio/adc/mt6375-auxadc.c": "mt6375_auxadc",
    "drivers/memory/mediatek/emi-cen.c": "emicen",
}
# Bump when the checkpoint layout (.repo/projects + .repo/project-objects),
# the key derivation, or the bootstrap/sync flags change. The flag set is
# NOT covered by the manifest hash in the key, so this version is the only
# invalidation mechanism for it; it is also the escape hatch if a shallow
# clone-depth=1 fetch loop keeps missing the exact key.
CACHE_KEY_VERSION = "1"
BSP_MODES = ("graph", "build")


def now():
    return datetime.now(timezone.utc).isoformat()


def bsp_mode():
    mode = os.environ.get("BSP_MODE", "build")
    if mode not in BSP_MODES:
        raise ValueError(f"Invalid BSP mode: {mode!r} (expected one of {BSP_MODES})")
    return mode


def cache_key():
    # Exact key for the .repo checkpoint cache: derived only from the
    # pinned manifest bytes, the pinned repo-tool revision, and the cache
    # layout version, so any source-layout change misses the cache and
    # repo sync (which always runs) repopulates it.
    digest = hashlib.sha256()
    digest.update(BSP_MANIFEST_PATH.read_bytes())
    digest.update(f"\n{REPO_REVISION}\n{CACHE_KEY_VERSION}\n".encode("utf-8"))
    return f"ack612-bsp-repo-v{CACHE_KEY_VERSION}-{digest.hexdigest()}"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value or ":" in value:
        raise ValueError(f"Invalid workspace path: {value}")
    if path.as_posix() != value or value == ".":
        raise ValueError(f"Non-canonical workspace path: {value}")
    return path


def manifest_projects(body):
    manifest = ET.fromstring(body)
    if manifest.findall("include") or manifest.findall("superproject"):
        raise ValueError("Manifest must be self-contained, without a runtime superproject")
    remotes = {item.attrib["name"]: item.attrib["fetch"] for item in manifest.findall("remote")}
    default = manifest.find("default")
    default_remote = default.attrib.get("remote") if default is not None else None
    projects = {}
    links = []
    for item in manifest.findall("project"):
        path = item.attrib.get("path", item.attrib["name"])
        safe_relative(path)
        if path in projects:
            raise ValueError(f"Duplicate project: {path}")
        remote = item.attrib.get("remote", default_remote)
        if remote not in remotes:
            raise ValueError(f"Unknown remote for {path}")
        projects[path] = {
            "name": item.attrib["name"], "revision": item.attrib["revision"],
            "url": remotes[remote].rstrip("/") + "/" + item.attrib["name"],
        }
        if item.findall("copyfile"):
            raise ValueError("Only the reviewed workspace links are allowed")
        for link in item.findall("linkfile"):
            links.append({"project": path, "src": link.attrib["src"], "dest": link.attrib["dest"]})
    return projects, links


def validate_manifest(body):
    projects, links = manifest_projects(body)
    if len(projects) != 32:
        raise ValueError(f"Unexpected BSP project count: {len(projects)}")
    for path, revision in EXPECTED_PINS.items():
        actual = projects.get(path, {}).get("revision")
        if actual != revision:
            raise ValueError(f"BSP pin mismatch for {path}: {actual} != {revision}")
    for path, info in projects.items():
        if not re.fullmatch(r"[0-9a-f]{40}", info["revision"]):
            raise ValueError(f"Unpinned project: {path}")
    # Non-donor projects must match the proven baseline lock revisions.
    # ACK sources live at the native "common" path (Kleaf toolchain reads
    # //common:build.config.constants); patch() links kernel-6.6 -> common
    # for the donor-era MGK layout.
    lock = load_json(BASELINE_LOCK_PATH)
    baseline = {item["path"]: item["revision"] for item in lock["projects"]}
    for path, info in projects.items():
        baseline_path = path
        if baseline_path in baseline and baseline[baseline_path] != info["revision"]:
            raise ValueError(f"BSP manifest diverges from baseline lock at {path}")
    required_links = [
        {"project": "build/kernel", "src": "kleaf/bazel.sh", "dest": "tools/bazel"},
        {"project": "build/kernel", "src": "kleaf/bzlmod/bazel.MODULE.bazel", "dest": "MODULE.bazel"},
        {"project": "build/kernel", "src": "kleaf/bzlmod/bazel.WORKSPACE.bzlmod", "dest": "WORKSPACE.bzlmod"},
    ]
    if sorted(links, key=lambda link: link["dest"]) != sorted(required_links, key=lambda link: link["dest"]):
        raise ValueError("Unexpected BSP workspace links")
    return projects


def enforce_build_policy():
    try:
        policy = load_json(POLICY_PATH)
    except (OSError, ValueError) as error:
        raise PermissionError("BSP build policy is missing or invalid; stop before kernel operations") from error
    if json.dumps(policy, sort_keys=True) != json.dumps(APPROVED_POLICY, sort_keys=True):
        raise PermissionError("BSP build policy differs from the approved scope")
    validate_manifest(BSP_MANIFEST_PATH.read_bytes())
    return policy


def patch_device_build_bazel(text):
    replacements = [
        ('    symbol_list = mgk_kmi_symbol_list,', '    symbol_list = None,'),
        ('    dtb_files = ["mediatek/klee.dtb", "mediatek/xiaomi_mt6899_common.dtb"],',
         '    dtb_files = [],  # ack612: device DTB generation prohibited in this project'),
    ]
    for old, new in replacements:
        if text.count(old) != 1:
            raise ValueError(f"BUILD.bazel patch anchor not found exactly once: {old.strip()[:60]}")
        text = text.replace(old, new)
    anchor = "# mgk_64_k66\n"
    if text.count(anchor) != 1:
        raise ValueError("BUILD.bazel ack_headers insertion anchor not found exactly once")
    insertion = (
        'load("//kernel_device_modules-6.6:kernel/kleaf/ack_headers.bzl", "ack_headers")\n'
        "\n"
        "filegroup(\n"
        '    name = "mtk_use_gki_unsafe_headers",\n'
        "    srcs = ack_headers,\n"
        "    visibility = [\"//visibility:public\"],\n"
        ")\n"
        "\n"
    )
    return text.replace(anchor, insertion + anchor)


def patch_mgk_64_bzl(text):
    if DEFER_MARKER in text:
        raise ValueError("Scheduler deferral patch already applied")
    for label in DEFERRED_KLEAF_LABELS:
        if label not in text:
            raise ValueError(f"Deferred kleaf label not present in donor mgk_64.bzl: {label}")
    for name in MGK64_ALL_LISTS:
        if not re.search(rf"^{re.escape(name)}\s*=", text, re.MULTILINE):
            raise ValueError(f"mgk_64.bzl module list not defined in donor file: {name}")
    for name in MGK64_PLATFORM_DICTS:
        if not re.search(rf"^{re.escape(name)}\s*=", text, re.MULTILINE):
            raise ValueError(f"mgk_64.bzl platform dict not defined in donor file: {name}")
    # NOTE: top-level for/if statements and variable redeclaration are
    # illegal in Starlark .bzl files; deferral must live in a function
    # (like the donor get_overlay_modules_list) called at load time.
    # Caught by CI runs 48988964316 and 48990111902.
    #
    # Order matters (CI run 48993095636 failed in the graph phase):
    # 1. Intra-list dedupe, preserve order, for every list define_mgk
    #    consumes. The donor common lists are sums of the loaded
    #    mgk_module_* base lists plus mgk_64_module_outs, and the ACK 6.12
    #    base already carries modules the donor list adds again
    #    (fs/pstore/pstore_blk.ko in mgk_64_common_eng_modules), so the
    #    duplicates live inside a single list, not between device/common.
    # 2. Scheduler deferral, removing every occurrence: kleaf labels from
    #    all kleaf lists; deferred device paths from all device lists and
    #    popped from all platform dicts, so get_real_modules_list in
    #    define_mgk cannot re-add them from a platform dict.
    # 3. Cross dedupe of device lists against the matching common list.
    # Mutation is in place (clear/extend, remove, pop) on lists/dicts
    # defined in this file; the loaded mgk_module_* lists are frozen and
    # never touched.
    block = ["", DEFER_MARKER]
    block.append('_ack612_deferred_kleaf = [')
    for label in DEFERRED_KLEAF_LABELS:
        block.append(f'    "{label}",')
    block.append("]")
    block.append('_ack612_deferred_device = [')
    for path in DEFERRED_DEVICE_PATHS:
        block.append(f'    "{path}",')
    block.append("]")
    block.append("def _ack612_dedupe_lists():")
    block.append("    for _lst in [")
    for name in MGK64_ALL_LISTS:
        block.append(f"        {name},")
    block.append("    ]:")
    block.append("        _seen = []")
    block.append("        for _item in list(_lst):")
    block.append("            if _item not in _seen:")
    block.append("                _seen.append(_item)")
    block.append("        _lst.clear()")
    block.append("        _lst.extend(_seen)")
    block.append("")
    block.append("def _ack612_defer_scheduler():")
    block.append("    _ack612_dedupe_lists()")
    # Remove-all via a for loop over a snapshot: Starlark has no `while`
    # (CI run 48998742632 rejected it at parse time; Python exec of the
    # same block cannot catch that, hence the no-while regression test).
    block.append("    for _lst in [" + ", ".join(MGK64_KLEAF_LISTS) + "]:")
    block.append("        for _item in _ack612_deferred_kleaf:")
    block.append("            for _candidate in list(_lst):")
    block.append("                if _candidate == _item:")
    block.append("                    _lst.remove(_candidate)")
    block.append("    for _lst in [" + ", ".join(MGK64_DEVICE_LISTS) + "]:")
    block.append("        for _path in _ack612_deferred_device:")
    block.append("            for _candidate in list(_lst):")
    block.append("                if _candidate == _path:")
    block.append("                    _lst.remove(_candidate)")
    block.append("    for _dct in [" + ", ".join(MGK64_PLATFORM_DICTS) + "]:")
    block.append("        for _path in _ack612_deferred_device:")
    block.append("            if _path in _dct:")
    block.append("                _dct.pop(_path)")
    block.append("    # Cross-dedupe device lists against the common lists: the same .ko")
    block.append("    # must not be claimed by both the common kernel_build outs and the")
    block.append("    # device module outs (on the pinned donor the only remaining overlap")
    block.append("    # after intra-list dedupe is mm/zsmalloc.ko, base list to base list).")
    block.append("    for _common, _device in [")
    block.append("        (mgk_64_common_modules, mgk_64_device_modules),")
    block.append("        (mgk_64_common_eng_modules, mgk_64_device_eng_modules),")
    block.append("        (mgk_64_common_userdebug_modules, mgk_64_device_userdebug_modules),")
    block.append("        (mgk_64_common_user_modules, mgk_64_device_user_modules),")
    block.append("    ]:")
    block.append("        for _item in list(_device):")
    block.append("            if _item in _common:")
    block.append("                _device.remove(_item)")
    block.append("")
    # Must run before deferral. Only mgk_64_common_user_modules is extended:
    # that is the list that feeds the `user` kernel_build which failed in run
    # 49002419604. common_modules belongs to the GKI base kernel build and
    # eng/userdebug lists are never built here, so declaring the paths there
    # would only risk "declared but not built" failures.
    block.append("_ack612_extra_module_outs = [")
    for path in ACK612_EXTRA_MODULE_OUTS:
        block.append(f'    "{path}",')
    block.append("]")
    block.append(f'_ack612_duplicate_device_out = "{ACK612_DUPLICATE_DEVICE_OUT}"')
    block.append("def _ack612_add_user_kernel_module_outs():")
    block.append("    for _path in _ack612_extra_module_outs:")
    block.append("        if _path not in mgk_64_common_user_modules:")
    block.append("            mgk_64_common_user_modules.append(_path)")
    block.append("")
    block.append("def _ack612_drop_duplicate_device_out():")
    block.append("    for _lst in [" + ", ".join(MGK64_DEVICE_LISTS) + "]:")
    block.append("        for _candidate in list(_lst):")
    block.append("            if _candidate == _ack612_duplicate_device_out:")
    block.append("                _lst.remove(_candidate)")
    block.append("    for _dct in [" + ", ".join(MGK64_PLATFORM_DICTS) + "]:")
    block.append("        if _ack612_duplicate_device_out in _dct:")
    block.append("            _dct.pop(_ack612_duplicate_device_out)")
    block.append("")
    block.append("_ack612_add_user_kernel_module_outs()")
    block.append("_ack612_drop_duplicate_device_out()")
    block.append("_ack612_defer_scheduler()")
    block.append("")
    return text + "\n".join(block)


def patch_remove_callback_void(text, key):
    old, new = REMOVE_VOID_SOURCE_PATCHES[key]
    if text.count(old) != 1:
        raise ValueError(f"remove callback anchor not found exactly once: {key}")
    return text.replace(old, new)


def mgk_local_repo_files(vendor_root):
    """Bzlmod equivalents of the donor WORKSPACE's generated repos.

    kleaf/bazel.WORKSPACE (MGK pin) defines @mgk_internal via
    new_local_repository(path="vendor/mediatek", BUILD.internal) and
    @mgk_ko via new_local_repository(path="vendor/mediatek/kernel_modules",
    BUILD.ko); WORKSPACE repos do not exist under Bzlmod, so patch()
    materializes local repos instead. The bool_flag defaults are the
    donor globs evaluated against the synced vendor tree: mgk_internal
    is true iff internal/*_enable markers exist (none on the klee pin,
    i.e. a customer build), msync2_lic is true iff msync2_frd_cus/ is
    non-empty. Main-repo labels use the canonical @@// form.
    """
    internal_default = any((vendor_root / "internal").glob("*_enable")) \
        if (vendor_root / "internal").is_dir() else False
    vendor_modules = vendor_root / "kernel_modules"
    if not internal_default and (vendor_modules / "internal").is_dir():
        internal_default = any((vendor_modules / "internal").glob("*_enable"))
    msync_dir = vendor_modules / "msync2_frd_cus"
    msync_default = msync_dir.is_dir() and any(msync_dir.iterdir())
    skylib = 'bazel_dep(name = "bazel_skylib", version = "1.7.1")\n'

    def module(name):
        return f'module(name = "{name}", version = "0.0.0")\n{skylib}'

    ko_lines = [
        'load("@bazel_skylib//rules:common_settings.bzl", "bool_flag")',
        'load("@bazel_skylib//lib:selects.bzl", "selects")',
        "",
        "bool_flag(",
        '    name = "msync2_lic",',
        # Starlark booleans are capitalized (True/False); lowercase
        # true/false is a parse error (CI run 49000488251).
        f"    build_setting_default = {msync_default},",
        '    visibility = ["//visibility:public"],',
        ")",
        'config_setting(name = "msync2_lic_set", flag_values = {":msync2_lic": "true"})',
        "",
    ]
    for version in ("6.1", "6.6", "mainline"):
        ko_lines += [
            "selects.config_setting_group(",
            f'    name = "msync2_lic_{version}_set",',
            f'    match_all = [":msync2_lic_set", "@@//build/bazel_mgk_rules:kernel_version_{version}"],',
            ")",
            "",
        ]
    return {
        "mgk_internal": {
            "MODULE.bazel": module("mgk_internal"),
            "BUILD.bazel": (
                'load("@bazel_skylib//rules:common_settings.bzl", "bool_flag")\n\n'
                "bool_flag(\n"
                '    name = "mgk_internal",\n'
                f"    build_setting_default = {internal_default},\n"
                '    visibility = ["//visibility:public"],\n'
                ")\n"
            ),
        },
        "mgk_ko": {
            "MODULE.bazel": module("mgk_ko"),
            "BUILD.bazel": "\n".join(ko_lines),
        },
    }


def patch_kconfig_ext(text):
    # Donor mm/Kconfig is a full 6.6-era copy of common mm/Kconfig, not an
    # addition: sourcing it in Kconfig.ext redefines every common symbol
    # and its choice values fail to parse (CI run 49001542614). The klee
    # defconfig sets none of the donor-only mm symbols. Same remedy as
    # the x6871 6.12 port, whose Kconfig.ext omits this line entirely.
    line = 'source "$(KCONFIG_EXT_PREFIX)mm/Kconfig"\n'
    if text.count(line) != 1:
        raise ValueError("Kconfig.ext mm source anchor not found exactly once")
    return text.replace(line, (
        "# ack612: donor mm/Kconfig is a full 6.6-era copy of common\n"
        "# mm/Kconfig; sourcing it duplicates all symbols. Intentionally\n"
        "# omitted (klee defconfig uses none of its donor-only symbols).\n"))


def patch_touchscreen_kconfig(text):
    # Synaptics DSX Kconfigs define choice values that error when the
    # files end up parsed twice in the ACK layout (run 49001542614);
    # klee defconfig explicitly leaves both DSX cores unset.
    result = text
    for name in ("synaptics_dsx_96789", "synaptics_dsx_96851"):
        line = f'source "$(KCONFIG_EXT_PREFIX)drivers/input/touchscreen/{name}/Kconfig"\n'
        if result.count(line) != 1:
            raise ValueError(f"touchscreen Kconfig {name} source anchor not found exactly once")
        result = result.replace(line, (
            f"# ack612: {name} omitted (DSX core unset in klee defconfig;\n"
            "# its choice values fail to parse when double-sourced).\n"))
    return result


def patch_build_config(text):
    old = 'MAKE_GOALS="$MAKE_GOALS\nmodules\ndtbs\n"'
    if text.count(old) != 1:
        raise ValueError("build.config MAKE_GOALS dtbs anchor not found exactly once")
    result = text.replace(old, 'MAKE_GOALS="$MAKE_GOALS\nmodules\n"')
    if "\ndtbs\n" in result:
        raise ValueError("dtbs goal remains after patch")
    return result


def policy(root, evidence):
    approved = enforce_operation(root, evidence)
    write_json(evidence / "approved-build-policy.json", approved)
    print("Policy: BSP modules only; scheduler deferred; no DTB generation, packaging, "
          "or device operations")


def resource_snapshot(root):
    existing = root
    while not existing.exists():
        existing = existing.parent
    disk = shutil.disk_usage(existing)
    result = {"at": now(), "system": platform.system(), "architecture": platform.machine(),
              "cpus": os.cpu_count(), "disk_free_bytes": disk.free, "disk_total_bytes": disk.total}
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        result["memory"] = {line.split(":", 1)[0]: line.split(":", 1)[1].strip()
                            for line in meminfo.read_text().splitlines()
                            if line.startswith(("MemTotal:", "MemAvailable:", "SwapTotal:", "SwapFree:"))}
    return result


def ci_paths():
    if os.environ.get("GITHUB_ACTIONS") != "true" or platform.system() != "Linux":
        raise ValueError("Kernel operations run only in GitHub Actions on Linux")
    if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
        raise ValueError("Unexpected CI repository")
    temp = Path(os.environ["RUNNER_TEMP"]).resolve()
    root = Path(os.environ.get("KERNEL_ROOT", str(temp / "ack612-bsp"))).resolve()
    if root == temp or not root.is_relative_to(temp):
        raise ValueError("Kernel workspace must be isolated beneath RUNNER_TEMP")
    evidence = CHECKOUT.resolve() / "ci-evidence-bsp"
    if evidence.resolve() != evidence:
        raise ValueError("CI evidence directory must not escape the checkout")
    return root, evidence


def enforce_operation(root, evidence):
    expected_root, expected_evidence = ci_paths()
    if root.resolve() != expected_root or evidence.resolve() != expected_evidence:
        raise ValueError("Operation paths differ from the isolated CI workspace and evidence directory")
    return enforce_build_policy()


def run_logged(root, evidence, name, args, capture=False, env=None):
    record = {"command": [str(arg) for arg in args], "cwd": str(root), "started_at": now(),
              "status": "running", "resources_before": resource_snapshot(root)}
    write_json(evidence / f"{name}.json", record)
    print(f"$ {shlex.join(record['command'])}", flush=True)
    started = time.monotonic()
    try:
        with (evidence / f"{name}.log").open("wb") as log:
            if capture:
                result = subprocess.run(args, cwd=root, env=env, stdout=subprocess.PIPE, stderr=log, check=False)
                (evidence / f"{name}.stdout").write_bytes(result.stdout)
                output = result.stdout.decode("utf-8")
                returncode = result.returncode
            else:
                output = None
                with subprocess.Popen(args, cwd=root, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT) as process:
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()
                    returncode = process.wait()
        record.update(returncode=returncode, status="success" if returncode == 0 else "failed")
    except Exception as error:
        record.update(status="failed", error=str(error))
        raise
    finally:
        record.update(finished_at=now(), duration_seconds=round(time.monotonic() - started, 3),
                      resources_after=resource_snapshot(root))
        write_json(evidence / f"{name}.json", record)
    if returncode:
        if capture:
            print((evidence / f"{name}.log").read_text(errors="replace"), file=sys.stderr)
        raise subprocess.CalledProcessError(returncode, args)
    return output


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def fetch_launcher(url):
    # gerrit.googlesource.com occasionally returns transient HTTP 503s;
    # retry a few times before failing bootstrap.
    last_error = None
    for attempt in range(4):
        try:
            with urlopen(url, timeout=90) as response:
                encoded = response.read(1024 * 1024 + 1)
            if len(encoded) > 1024 * 1024:
                raise ValueError("Repo launcher response exceeds size limit")
            body = base64.b64decode(encoded, validate=True)
            if hashlib.sha256(body).hexdigest() != REPO_HASH:
                raise ValueError("Repo launcher hash mismatch")
            return body
        except Exception as error:
            last_error = error
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
    raise last_error


def bootstrap(root, evidence):
    approved = enforce_operation(root, evidence)
    validate_manifest(BSP_MANIFEST_PATH.read_bytes())
    if root.exists():
        raise FileExistsError("Refusing to reuse or remove a kernel workspace")
    snapshot = resource_snapshot(root)
    write_json(evidence / "host-before-sync.json", snapshot)
    if snapshot["architecture"] not in ("x86_64", "AMD64"):
        raise ValueError("Pinned prebuilts require Linux x86-64")
    if snapshot["disk_free_bytes"] < 20 * 1024**3:
        raise ValueError("Less than 20 GiB free before sync; no automatic host cleanup or paid runner")
    revision = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("CI manifest revision must be a full commit SHA")
    shutil.copyfile(BSP_MANIFEST_PATH, evidence / "bsp-manifest.xml")
    write_json(evidence / "scope.json", {
        "scope": approved["scope"], "ci_revision": revision,
        "run_id": os.environ.get("GITHUB_RUN_ID"), "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "build_policy": approved,
        "layout_note": "ACK 6.12.97 at common, symlinked as kernel-6.6 for donor-era MGK pin",
        "device_operations": "none", "dtb_generation": "prohibited",
    })
    launcher = evidence / "repo"
    launcher_url = f"https://gerrit.googlesource.com/git-repo/+/{REPO_REVISION}/repo?format=TEXT"
    launcher.write_bytes(fetch_launcher(launcher_url))
    root.mkdir(parents=True)
    run_logged(root, evidence, "repo-init", [
        sys.executable, str(launcher), "init", "-u", f"https://github.com/{REPOSITORY}",
        "-b", revision, "-m", "bsp-manifest.xml", "--depth=1", "--no-clone-bundle",
        "--no-use-superproject",
        "--repo-url=https://gerrit.googlesource.com/git-repo", f"--repo-rev={REPO_REVISION}",
    ])


def sync(root, evidence):
    enforce_operation(root, evidence)
    run_logged(root, evidence, "repo-sync", [
        sys.executable, str(evidence / "repo"), "sync", "-c", "-j4", "--no-tags",
        "--no-clone-bundle", "--no-use-superproject", "--fail-fast",
    ])


def patch(root, evidence):
    enforce_operation(root, evidence)
    device = root / "kernel_device_modules-6.6"
    report = {"files": {}}

    # Legacy layout link: donor/MGK-era rules address the kernel as
    # //kernel-6.6:* while Kleaf reads //common:build.config.constants.
    common_link = root / "kernel-6.6"
    common_target = root / "common"
    if common_link.is_symlink() or common_link.exists():
        if not common_link.is_symlink() or common_link.resolve() != common_target.resolve():
            raise ValueError("kernel-6.6 exists but is not a symlink to this workspace common tree")
    else:
        common_link.symlink_to("common", target_is_directory=True)

    def transform(relpath, func):
        path = root / relpath
        if not path.is_file():
            raise FileNotFoundError(f"Expected synced file missing: {relpath}")
        before = path.read_bytes()
        after = func(before.decode("utf-8")).encode("utf-8")
        path.write_bytes(after)
        report["files"][relpath] = {
            "sha256_before": hashlib.sha256(before).hexdigest(),
            "sha256_after": hashlib.sha256(after).hexdigest(),
            "bytes_before": len(before), "bytes_after": len(after),
        }

    transform("kernel_device_modules-6.6/BUILD.bazel", patch_device_build_bazel)
    transform("kernel_device_modules-6.6/kernel/kleaf/mgk_64.bzl", patch_mgk_64_bzl)
    transform("kernel_device_modules-6.6/build.config.mtk_kernel_device_modules", patch_build_config)
    transform("kernel_device_modules-6.6/Kconfig.ext", patch_kconfig_ext)
    transform("kernel_device_modules-6.6/drivers/input/touchscreen/Kconfig",
              patch_touchscreen_kconfig)
    for relpath, key in REMOVE_VOID_SOURCE_PATHS.items():
        transform("kernel_device_modules-6.6/" + relpath,
                  lambda text, key=key: patch_remove_callback_void(text, key))

    ack_headers = device / "kernel/kleaf/ack_headers.bzl"
    ack_headers.write_bytes(ACK_HEADERS_PATH.read_bytes())
    report["files"]["kernel_device_modules-6.6/kernel/kleaf/ack_headers.bzl"] = {
        "copied_from": "ci/bsp/ack_headers.bzl", "sha256_after": sha256(ack_headers),
    }

    fake_manifest = device / "fake_manifest.xml"
    if not fake_manifest.is_file() or "kernel-6.6" not in fake_manifest.read_text(encoding="utf-8"):
        raise ValueError("Donor fake_manifest.xml missing or does not name kernel-6.6")

    # Local @mgk_info repository (generated dict from the Kleaf build inputs).
    mgk_info = root / "mgk_info"
    mgk_info.mkdir(exist_ok=True)
    (mgk_info / "MODULE.bazel").write_text('module(name = "mgk_info", version = "0.0.0")\n', encoding="utf-8")
    (mgk_info / "BUILD.bazel").write_text(
        'package(default_visibility = ["//visibility:public"])\n\n'
        'filegroup(name = "all_files", srcs = glob(["*.bzl"]))\n', encoding="utf-8")
    (mgk_info / "dict.bzl").write_text('DEFCONFIG_OVERLAYS = "klee.config"\n', encoding="utf-8")
    (mgk_info / "kernel_version.bzl").write_text('kernel_version = "6.6"\n', encoding="utf-8")

    # Local @mgk_internal / @mgk_ko repositories (donor WORKSPACE defined
    # both as new_local_repository over the vendor tree; see
    # mgk_local_repo_files). Defaults are computed from the synced tree.
    report["local_repos"] = {}
    for repo_name, repo_files in mgk_local_repo_files(root / "vendor" / "mediatek").items():
        repo_dir = root / repo_name
        repo_dir.mkdir(exist_ok=True)
        report["local_repos"][repo_name] = {}
        for filename, text in repo_files.items():
            target = repo_dir / filename
            target.write_text(text, encoding="utf-8")
            report["local_repos"][repo_name][filename] = sha256(target)

    module_bazel = root / "MODULE.bazel"
    content = module_bazel.read_bytes() if module_bazel.is_symlink() or module_bazel.exists() else b""
    additions = b""
    for repo_name in ("mgk_info", "mgk_internal", "mgk_ko"):
        if f'module_name = "{repo_name}"'.encode() not in content:
            additions += (
                f'\nbazel_dep(name = "{repo_name}", version = "0.0.0")\n'
                f'local_path_override(module_name = "{repo_name}", path = "{repo_name}")\n'
            ).encode("utf-8")
    if additions:
        if module_bazel.is_symlink() or module_bazel.exists():
            module_bazel.unlink()
        module_bazel.write_bytes(content + additions)

    # MGK resolves vendor modules through ../vendor/mediatek relative to the
    # workspace; link it inside the isolated runner temp area only.
    link = root.parent / "vendor" / "mediatek"
    link.parent.mkdir(parents=True, exist_ok=True)
    target = (root / "vendor" / "mediatek").resolve()
    if link.is_symlink() or link.exists():
        if link.resolve() != target:
            raise ValueError("Parent vendor/mediatek link does not belong to this workspace")
    else:
        link.symlink_to(target, target_is_directory=True)

    (device / "device.bazelrc").write_text(
        "common --incompatible_disallow_empty_glob=false\n", encoding="utf-8")

    # Donor source compatibility fixes (6.6 -> ACK 6.12). This is the shared
    # patch point for GitHub Actions and the VPS script; run it inside
    # patch() so no entry point can build the unported donor tree. The tool
    # is idempotent, checkpoint-cached, and scoped to
    # kernel_device_modules-6.6 only; ACK/Kleaf sources stay unpatched.
    donor_env = os.environ.copy()
    donor_env["ACK612_EVIDENCE_DIR"] = str(evidence)
    run_logged(root, evidence, "donor-fix", [
        sys.executable,
        str(CHECKOUT / "tools" / "fix_ack612_donor.py"),
        "--root", str(root),
    ], env=donor_env)
    donor_report = evidence / "donor-fix-report.json"
    if not donor_report.is_file():
        raise ValueError("Donor-fix report missing after donor-fix step")
    report["donor_fix"] = {
        "tool": "tools/fix_ack612_donor.py",
        "report": "ci-evidence-bsp/donor-fix-report.json",
        "tool_sha256": sha256(CHECKOUT / "tools" / "fix_ack612_donor.py"),
    }

    report["deferred_kleaf_labels"] = DEFERRED_KLEAF_LABELS
    report["deferred_device_paths"] = DEFERRED_DEVICE_PATHS
    report["ack612_extra_module_outs"] = ACK612_EXTRA_MODULE_OUTS
    report["ack612_extra_module_outs_scope"] = "mgk_64_common_user_modules only"
    report["ack612_dropped_device_out"] = ACK612_DUPLICATE_DEVICE_OUT
    report["layout"] = "ACK 6.12.97 at kernel-6.6 path; donor-era MGK pin 4ee34fc0; kernel_version flag 6.6"
    write_json(evidence / "patch-report.json", report)
    print("Workspace patch applied: symbol_list=None, dtb_files=[], ack_headers, mgk_info, "
          "mgk_internal/mgk_ko local repos, scheduler deferrals, ACK 6.12 user module_outs, "
          "void .remove callbacks, dtbs goal removed")


def verify_sources(root, evidence, name):
    projects = validate_manifest(BSP_MANIFEST_PATH.read_bytes())
    records = []
    for path, info in sorted(projects.items()):
        project = root / path
        if not project.resolve().is_relative_to(root):
            raise ValueError("Project escapes isolated workspace")
        head = git(project, "rev-parse", "HEAD")
        status = git(project, "status", "--porcelain", "--untracked-files=no")
        records.append({"path": path, "expected": info["revision"], "actual": head,
                        "tracked_status": status})
    write_json(evidence / f"{name}.json", records)
    if any(item["actual"] != item["expected"] for item in records):
        raise ValueError("Source HEAD gate failed")
    tracked_dirty = [item["path"] for item in records
                     if item["path"] != "kernel_device_modules-6.6" and item["tracked_status"]]
    if tracked_dirty:
        raise ValueError(f"Unexpected tracked changes outside patched donor tree: {tracked_dirty}")
    if git(root / ".repo/repo", "rev-parse", "HEAD") != REPO_REVISION:
        raise ValueError("Repo implementation revision mismatch")
    if git(root / ".repo/manifests", "rev-parse", "HEAD") != os.environ["GITHUB_SHA"]:
        raise ValueError("CI manifest checkout revision mismatch")


def preflight(root, evidence):
    enforce_operation(root, evidence)
    if not (evidence / "patch-report.json").is_file():
        raise ValueError("Patch step must run before preflight")
    verify_sources(root, evidence, "sources-before-build")
    device = root / "kernel_device_modules-6.6"
    build_bazel = (device / "BUILD.bazel").read_text(encoding="utf-8")
    if "symbol_list = None," not in build_bazel or "dtb_files = []," not in build_bazel:
        raise ValueError("BUILD.bazel patch markers missing")
    if DEFER_MARKER not in (device / "kernel/kleaf/mgk_64.bzl").read_text(encoding="utf-8"):
        raise ValueError("Scheduler deferral marker missing")
    build_config = (device / "build.config.mtk_kernel_device_modules").read_text(encoding="utf-8")
    if "\ndtbs\n" in build_config:
        raise ValueError("dtbs goal still present in build.config")
    version = (root / "kernel-6.6/Makefile").read_text()
    for key, value in (("VERSION", "6"), ("PATCHLEVEL", "12"), ("SUBLEVEL", "97")):
        if not re.search(rf"^{key}\s*=\s*{value}\s*$", version, re.MULTILINE):
            raise ValueError("Unexpected ACK kernel version at kernel-6.6 path")
    clang = "prebuilts/clang/host/linux-x86/clang-r536225/bin/clang"
    clang_version = run_logged(root, evidence, "clang-version", [clang, "--version"], capture=True)
    if "19.0.1" not in clang_version:
        raise ValueError("Unexpected compiler version")
    bazel_version = run_logged(root, evidence, "bazel-version", [
        "prebuilts/kernel-build-tools/bazel/linux-x86_64/bazel", "--version"], capture=True)
    if not re.fullmatch(r"bazel \d+\.\d+\.\d+.*", bazel_version.strip()):
        raise ValueError("Unexpected Bazel version output")
    run_logged(root, evidence, "host-openssl", ["openssl", "version"])
    snapshot = resource_snapshot(root)
    write_json(evidence / "host-after-sync.json", snapshot)
    if snapshot["disk_free_bytes"] < 10 * 1024**3:
        raise ValueError("Less than 10 GiB free after sync; stop before compilation")
    write_json(evidence / "build-environment.json", {
        "mode": bsp_mode(),
        "target": BUILD_TARGET,
        "kernel_version_flag": "6.6 (legacy layout scaffolding via kernel-6.6 symlink; sources are ACK 6.12.97)",
        "defconfig_overlays": "klee.config",
        "support_platform": "mt6899",
        "scheduler_modules": "deferred",
        "dtb_generation": "prohibited (dtb_files=[] and dtbs goal removed)",
        "bazel_version": bazel_version.strip(),
    })


def bazel_build_args(root, graph_only=False):
    args = [
        "tools/bazel", f"--output_user_root={root / 'out_bazel'}",
        "--host_jvm_args=-Xmx3g", "build",
        "--config=stamp",
        f"--repo_manifest={root / 'kernel_device_modules-6.6/fake_manifest.xml'}",
        "--experimental_writable_outputs",
        "--allow_ddk_unsafe_headers=1",
        "--user_ddk_unsafe_headers=//kernel_device_modules-6.6:mtk_use_gki_unsafe_headers",
        "--repo_env=KERNEL_VERSION=kernel-6.6",
        "--repo_env=KERNEL_BUILD_VARIANT=user",
        "--repo_env=DEFCONFIG_OVERLAYS=klee.config",
        "--repo_env=SUPPORT_PLATFORM=mt6899",
        "--repo_env=TARGET_DEVICE=klee",
        "--jobs=2", "--make_jobs=2",
        "--verbose_failures",
        "--//build/bazel_mgk_rules:kernel_version=6.6",
        BUILD_TARGET,
    ]
    if graph_only:
        # Graph-only validation: identical arguments plus --nobuild right
        # after `build`, so filegroup/Kleaf graph errors surface without
        # paying for a full compile.
        args.insert(args.index("build") + 1, "--nobuild")
    return args


def _bazel_env(root):
    env = os.environ.copy()
    env["SOURCE_DATE_EPOCH"] = git(root / "kernel-6.6", "show", "-s", "--format=%ct", "HEAD")
    env["TMPDIR"] = str(root / "tmp")
    (root / "tmp").mkdir(exist_ok=True)
    env["BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN"] = "1"
    return env


def build(root, evidence):
    enforce_operation(root, evidence)
    if bsp_mode() != "build":
        raise ValueError("Build command refused in graph mode; use the graph command")
    if not (evidence / "patch-report.json").is_file():
        raise ValueError("Patch step must run before build")
    run_logged(root, evidence, "build-command", bazel_build_args(root), env=_bazel_env(root))


def graph(root, evidence):
    enforce_operation(root, evidence)
    if bsp_mode() != "graph":
        raise ValueError("Graph command refused outside graph mode; set BSP_MODE=graph")
    if not (evidence / "patch-report.json").is_file():
        raise ValueError("Patch step must run before graph validation")
    run_logged(root, evidence, "graph-command", bazel_build_args(root, graph_only=True),
               env=_bazel_env(root))


def collect(root, evidence):
    enforce_operation(root, evidence)
    if bsp_mode() != "build":
        raise ValueError("Nothing to collect in graph mode (no compilation ran)")
    if load_json(evidence / "build-command.json")["status"] != "success":
        raise ValueError("Build did not succeed; nothing to collect")
    source = root / "bazel-bin" / INSTALL_SUBPATH
    if not source.is_dir():
        raise FileNotFoundError(f"Install output missing: {source}")
    destination = CHECKOUT / "modules-artifact"
    if destination.exists():
        raise FileExistsError("Refusing to overwrite collected modules artifact")
    shutil.copytree(source, destination)
    records = []
    for path in sorted(destination.rglob("*")):
        if path.is_file():
            records.append({"path": path.relative_to(destination).as_posix(),
                            "bytes": path.stat().st_size, "sha256": sha256(path)})
    ko_count = sum(1 for item in records if item["path"].endswith(".ko"))
    if ko_count == 0:
        raise ValueError("Collected output contains no .ko files")
    write_json(evidence / "modules-manifest.json", {
        "at": now(), "target": BUILD_TARGET, "ko_count": ko_count,
        "file_count": len(records), "files": records,
    })
    print(f"Collected {ko_count} .ko files ({len(records)} files total)")


def diagnostics(root, evidence):
    write_json(evidence / "host-final.json", resource_snapshot(root))
    mode = bsp_mode()
    milestone_names = ["policy", "bootstrap", "repo-init", "sync", "repo-sync", "patch",
                       "preflight", mode]
    if mode == "build":
        milestone_names.append("collect")
    milestones = {}
    for name in milestone_names:
        path = evidence / f"{name}.json"
        try:
            milestones[name] = load_json(path).get("status", "unknown") if path.exists() else "not-run"
        except (ValueError, OSError):
            milestones[name] = "unreadable-record"
    write_json(evidence / "milestones.json", milestones)

    error_lines = []
    build_log = evidence / f"{mode}-command.log"
    if build_log.is_file():
        for line in build_log.read_text(errors="replace").splitlines():
            lowered = line.lower()
            if any(mark in lowered for mark in ("error:", "failed", "undefined!", "exec format")):
                error_lines.append(line.strip()[:300])
    (evidence / "error-summary.txt").write_text(
        f"matched error lines: {len(error_lines)}\n" + "\n".join(error_lines[:300]) + "\n",
        encoding="utf-8")

    ko_note = "not-run (graph mode: no compilation ran)" if mode == "graph" else "not-run"
    out_dir = root / "bazel-bin" / INSTALL_SUBPATH
    if out_dir.is_dir():
        ko_note = f"{sum(1 for _ in out_dir.rglob('*.ko'))} .ko files in install output"
    summary = [f"# ACK 6.12 BSP modules first attempt (mode: {mode})", "",
               "| Milestone | Status |", "| --- | --- |"]
    summary += [f"| {name} | {status} |" for name, status in milestones.items()]
    summary += ["", f"Build target: {BUILD_TARGET}",
                f"Install output: {ko_note}",
                f"Error summary lines: {len(error_lines)} (see error-summary.txt)",
                "",
                "Layout scaffolding: ACK 6.12.97 at common, symlinked as kernel-6.6, with donor-era MGK pin;",
                "scheduler modules deferred; DTB generation prohibited (dtb_files=[]).",
                "A failed first attempt is expected to enumerate port errors per subsystem;",
                f"see error-summary.txt and {mode}-command.log in this diagnostics artifact.",
                "No device operations, image packaging, or partition writes were performed."]
    text = "\n".join(summary) + "\n"
    (evidence / "summary.md").write_text(text, encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(text)


def result(root, evidence):
    mode = bsp_mode()
    try:
        record = load_json(evidence / f"{mode}-command.json")
    except (OSError, ValueError):
        # The graph/build step never ran (earlier gate failed first); that
        # is a failed result, not a crash.
        print(f"BSP {mode} status: not-run (no {mode}-command record; see diagnostics artifact)")
        return 1
    print(f"BSP {mode} status: {record.get('status')} (see diagnostics artifact)")
    return 0 if record.get("status") == "success" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("validate", "cache-key", "policy", "bootstrap", "sync", "patch",
                                            "preflight", "build", "graph", "collect", "diagnostics", "result"))
    args = parser.parse_args()
    if args.command == "cache-key":
        print(cache_key())
        return
    if args.command == "diagnostics":
        root, evidence = ci_paths()
        diagnostics(root, evidence)
        return
    if args.command == "validate":
        validate_manifest(BSP_MANIFEST_PATH.read_bytes())
        print("BSP manifest, donor pins, and baseline-lock consistency: PASS")
        return
    if args.command == "result":
        _, evidence = ci_paths()
        raise SystemExit(result(None, evidence))
    root, evidence = ci_paths()
    record = {"status": "running", "started_at": now()}
    path = evidence / f"{args.command}.json"
    write_json(path, record)
    try:
        enforce_operation(root, evidence)
        globals()[args.command](root, evidence)
        record["status"] = "success"
    except Exception as error:
        record.update(status="failed", error=str(error))
        raise
    finally:
        record["finished_at"] = now()
        write_json(path, record)


if __name__ == "__main__":
    main()
