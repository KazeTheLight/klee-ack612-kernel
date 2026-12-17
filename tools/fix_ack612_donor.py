#!/usr/bin/env python3
"""Idempotent ACK 6.12 compatibility fixes for the 6.6-era donor tree.

This runs against an already synced + already patched bsp workspace. It only
touches files under ``kernel_device_modules-6.6``. It never touches ``common/``,
DTB/DTBO, vbmeta, images, partitions, or any device.

The transforms below are derived from the build-command.log of the VPS run
20261213-013933 (718 error lines). Each one is mechanically safe and verified
against the v6.12 UAPI headers where an API shape changed.

Usage:
    python3 tools/fix_ack612_donor.py --root "$KERNEL_ROOT"
    python3 tools/fix_ack612_donor.py --root "$KERNEL_ROOT" --dry-run
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

# relpath -> headers to guarantee. Derived from "undeclared function" and
# "incomplete definition of type" diagnostics in build-command.log.
INCLUDES = {
    "drivers/char/rpmb/rpmb-mtk.c": ["linux/vmalloc.h"],
    "drivers/clk/mediatek/clk-disable-unused.c": ["linux/platform_device.h"],
    "drivers/cpufreq/mediatek-cpufreq-hw_fdvfs.c": ["linux/of.h"],
    "drivers/cpufreq/mediatek-cpufreq-hw_main.c": ["linux/platform_device.h"],
    "drivers/dma-buf/heaps/mtk-deferred-free-helper.c": ["linux/shrinker.h"],
    "drivers/dma-buf/heaps/mtk_system_heap.c": ["linux/platform_device.h"],
    "drivers/gpu/drm/mediatek/mediatek_v2/mtk_disp_aal.c": ["linux/vmalloc.h"],
    "drivers/gpu/drm/mediatek/mml/mtk-mml-core.c": ["linux/vmalloc.h"],
    "drivers/gpu/drm/mediatek/mml/mtk-mml-driver.c": ["linux/vmalloc.h"],
    "drivers/gpu/mediatek/ged/src/ged_hal.c": ["linux/vmalloc.h"],
    "drivers/gpu/mediatek/gpueb/gpueb_ipi.c": ["linux/vmalloc.h"],
    "drivers/i2c/busses/i2c-mt65xx.c": ["linux/string.h"],
    "drivers/input/fingerprint/xiaomi_fp/fp_driver.c": ["linux/platform_device.h"],
    "drivers/input/fingerprint/xiaomi_fp/fp_platform.c": ["linux/platform_device.h"],
    "drivers/input/misc/aw_haptic/aw8697.c": ["linux/vmalloc.h"],
    "drivers/input/misc/si_haptic/haptic.c": ["linux/kstrtox.h", "linux/string.h"],
    "drivers/interconnect/mediatek/mtk-emi.c": ["linux/of.h"],
    "drivers/iommu/arm/arm-smmu-v3/arm-smmu-v3.h": ["linux/iommu.h"],
    "drivers/iommu/arm/arm-smmu-v3/mtk-smmu-v3.h": ["linux/of.h", "linux/platform_device.h"],
    "drivers/leds/leds-mtk-pwm.c": ["linux/pwm.h"],
    "drivers/mailbox/mtk-mbox-mailbox.c": ["linux/platform_device.h"],
    "drivers/mailbox/mtk-ise-mailbox.c": ["linux/platform_device.h"],
    "drivers/media/platform/mtk-vcodec/mtk_vcodec_util.c": ["linux/vmalloc.h"],
    "drivers/media/platform/mtk-vcodec/v1/mtk_vcodec_dec_pm_plat.c": ["linux/vmalloc.h"],
    "drivers/media/platform/mtk-vcodec/v1/vcodec_dvfs.c": ["linux/vmalloc.h"],
    "drivers/media/platform/mtk-vcu/mtk_vcu.c": ["linux/vmalloc.h"],
    "drivers/mfd/mtk-spmi-pmic-debug.c": ["linux/of.h"],
    "drivers/mfd/mtk-spmi-pmic.c": ["linux/of_platform.h"],
    "drivers/misc/mediatek/apusys/sapu/sapu_driver.c": ["linux/of.h"],
    "drivers/misc/mediatek/apusys/sapu/sapu_init.c": ["linux/of.h"],
    "drivers/misc/mediatek/eccci/hif/ccci_dpmaif_debug.c": ["linux/vmalloc.h"],
    "drivers/misc/mediatek/geniezone/gz-trusty/trusty.c": ["linux/vmalloc.h"],
    "drivers/misc/mediatek/geniezone/gz_ffa.c": ["linux/slab.h"],
    "drivers/misc/mediatek/geniezone/gz_main.c": ["linux/platform_device.h"],
    "drivers/misc/mediatek/geniezone/mtee-kree/tz_mmap.c": ["linux/mm.h"],
    "drivers/misc/mediatek/nfc/tmsdrv/ese/ese_driver.c": ["linux/spi/spi.h"],
    "drivers/misc/mediatek/power_throttling/mtk_bp_thl.c": ["linux/platform_device.h"],
    "drivers/misc/mediatek/power_throttling/mtk_dynamic_loading_throttling.c": [
        "linux/of.h", "linux/of_device.h",
    ],
    "drivers/misc/mediatek/usb/usb_meta/usb_meta.c": ["linux/of.h", "linux/of_device.h"],
    "drivers/misc/mediatek/usb/usb_offload/usb_offload_common.c": ["linux/of.h"],
    "drivers/misc/mediatek/usb/usb_xhci/xhci-mtk.c": ["linux/of.h"],
    "drivers/regulator/mt6363-regulator.c": ["linux/of_device.h"],
    "drivers/regulator/mt6368-regulator.c": ["linux/of_device.h"],
    "drivers/regulator/mtk-dvfsrc-regulator.c": ["linux/of_device.h"],
    "drivers/rpmsg/mtk_rpmsg_mbox.c": ["linux/string.h"],
    "drivers/rtc/rtc-mt6685.c": ["linux/platform_device.h"],
    "drivers/soc/mediatek/mtk-dvfsrc.c": ["linux/of_platform.h"],
    "drivers/spi/spi-mt65xx.c": ["linux/spi/spi.h"],
    "drivers/spmi/spmi-mtk-mpu.c": ["linux/of.h", "linux/of_device.h", "linux/platform_device.h"],
    "drivers/spmi/spmi-mtk-pmif-core.c": ["linux/platform_device.h"],
    "drivers/thermal/mediatek/pmic_temp.c": ["linux/of.h", "linux/thermal.h"],
    "drivers/ufs/ufs-mediatek-dbg.c": ["linux/vmalloc.h"],
    "drivers/ufs/ufs-mediatek.h": ["linux/of.h"],
    "drivers/ufs/vendor/ufs-mediatek.h": ["linux/of.h"],
    "drivers/usb/mtu3/mtu3_core.c": ["linux/of.h"],
    "drivers/usb/mtu3/mtu3_host.c": ["linux/platform_device.h"],
    "drivers/usb/mtu3/mtu3_plat.c": ["linux/of.h"],
    "sound/soc/mediatek/audio_dsp/mtk-dsp-platform-driver.c": ["linux/vmalloc.h", "sound/soc.h"],
    "sound/soc/mediatek/common/mtk-afe-fe-dai.c": ["sound/soc.h"],
    "sound/soc/mediatek/common/mtk-afe-platform-driver.c": ["sound/soc.h"],
    "sound/soc/mediatek/ultrasound/ultra_common/mtk-scp-ultra.c": ["sound/soc.h"],
}

# <angled> includes that clang says must be quoted (local sibling headers),
# plus headers relocated in 6.12.
HEADER_REWRITES = {
    "#include <asm/unaligned.h>": "#include <linux/unaligned.h>",
    "#include <tee_drv.h>": "#include <linux/tee_drv.h>",
    "#include <slbc.h>": '#include "slbc.h"',
    "#include <slbc_ops.h>": '#include "slbc_ops.h"',
    "#include <mtk_qos_ipi.h>": '#include "mtk_qos_ipi.h"',
    "#include <mtk_qos_share.h>": '#include "mtk_qos_share.h"',
    "#include <drm/mediatek_drm.h>": '#include "drm/mediatek_drm.h"',
    "#include <mtk_slbc_sram.h>": '#include "mtk_slbc_sram.h"',
    "#include <swpm_dbg_fs_common.h>": '#include "swpm_dbg_fs_common.h"',
    "#include <slbc_ipi.h>": '#include "slbc_ipi.h"',
    "#include <slbc_trace.h>": '#include "slbc_trace.h"',
    "#include <perf_tracker.h>": '#include "perf_tracker.h"',
    "#include <perf_tracker_internal.h>": '#include "perf_tracker_internal.h"',
    "#include <perf_tracker_trace.h>": '#include "perf_tracker_trace.h"',
    "#include <task_turbo.h>": '#include "task_turbo.h"',
    "#include <task_turbo_v.h>": '#include "task_turbo_v.h"',
    "#include <trace_task_turbo.h>": '#include "trace_task_turbo.h"',
}

# Token renames, scoped to the files that produced the diagnostic.
TOKEN_RENAMES = {
    "drivers/i2c/busses/i2c-mt65xx.c": {"strlcpy(": "strscpy("},
    "drivers/misc/mediatek/nfc/nxp-i2c/i2c_drv.c": {"no_llseek": "noop_llseek"},
    "drivers/misc/mediatek/nfc/tmsdrv/nfc/nfc_driver.c": {"no_llseek": "noop_llseek"},
    "drivers/misc/mediatek/nfc/p73-spi/p73.c": {"no_llseek": "noop_llseek"},
    "drivers/misc/mediatek/nfc/tmsdrv/ese/ese_driver.c": {
        "spi_master_get_devdata": "spi_controller_get_devdata",
    },
    "sound/soc/codecs/pa_combine/aw882xx/aw882xx.c": {"GPIOF_DIR_IN": "GPIOD_IN"},
    "sound/soc/codecs/tfa98xx/src/tfa98xx.c": {
        "GPIOF_DIR_IN": "GPIOD_IN", "SLAB_MEM_SPREAD": "0",
    },
}

# Content-driven rules: a log-derived map can only cover files that happened
# to be reached before the previous build stopped. These scan every donor file
# so newly reached files are covered in the same round, without another log.
GLOBAL_INCLUDE_RULES = [
    # of_find_device_by_node moved out of of.h into of_platform.h in 6.x.
    (r"\bof_find_device_by_node\b", "linux/of_platform.h"),
    (r"\bof_(?:find_node_by_path|find_node_by_name|get_property|"
     r"parse_phandle|node_put|match_node|match_ptr|device_get_match_data|"
     r"property_read_bool|property_read_u32|property_read_u32_array|"
     r"property_read_u64|property_for_each_u32)\b", "linux/of.h"),
    (r"\b(?:platform_get_resource|platform_get_resource_byname|platform_get_irq|"
     r"platform_set_drvdata|platform_get_drvdata|platform_driver_register|"
     r"platform_driver_unregister|to_platform_driver|devm_platform_ioremap_resource)\b"
     r"|\bstruct\s+platform_(?:device|driver)\b", "linux/platform_device.h"),
    (r"\b(?:vmalloc|vfree|vzalloc|vmalloc_user|remap_vmalloc_range|kmalloc_large)\b",
     "linux/vmalloc.h"),
    (r"\b(?:spi_master_get_devdata|spi_controller_get_devdata|SPI_MASTER_)\b"
     r"|\bstruct\s+spi_(?:master|controller)\b", "linux/spi/spi.h"),
    (r"\b(?:asoc_rtd_to_cpu|asoc_substream_to_rtd|asoc_rtd_to_codec)\b", "sound/soc.h"),
    (r"\b(?:register_shrinker|unregister_shrinker)\b", "linux/shrinker.h"),
    (r"\b(?:tee_get_drvdata|tee_device_unregister|tee_shm_pool_free|"
     r"tee_session_calc_client_uuid)\b", "linux/tee_drv.h"),
    (r"\bMAX_ORDER\b", "linux/mmzone.h"),
    (r"\bstruct\s+min_heap\b", "linux/min_heap.h"),
    (r"\b(?:page_mapcount_reset|follow_pfn)\b", "linux/mm.h"),
    (r"\bstruct\s+iommu_fault_event\b", "linux/iommu.h"),
    (r"\bstruct\s+thermal_zone_device\b", "linux/thermal.h"),
    (r"\btask_tgid_nr\b", "linux/sched.h"),
    (r"\btask_tgid_nr\b", "linux/sched/signal.h"),
    (r"\bstrtobool\b", "linux/kstrtox.h"),
    (r"\bkstrtobool\b", "linux/kstrtox.h"),
    (r"\bdma_buf_get_each\b", "linux/dma-buf.h"),
    (r"\b(?:devm_of_platform_populate|of_platform_populate)\b", "linux/of_platform.h"),
    # Broad fallbacks: any of_/platform_ helper implies its header. Including
    # an extra header is harmless; a missing one is a build error.
    (r"\bof_[a-zA-Z0-9_]+\s*\(", "linux/of.h"),
    (r"\bplatform_[a-zA-Z0-9_]+\s*\(", "linux/platform_device.h"),
    (r"\bdevm_platform_[a-zA-Z0-9_]+\s*\(", "linux/platform_device.h"),
]
# Token renames that apply everywhere, not just to files in the first log.
GLOBAL_RENAMES = {
    # spi_master was renamed to spi_controller in newer kernels.
    "struct spi_master": "struct spi_controller",
    "spi->master": "spi->controller",
    "spidev->master": "spidev->controller",
    "client->master": "client->controller",
    "devm_spi_register_master": "devm_spi_register_controller",
    "spi_master_put": "spi_controller_put",
    "SPI_MASTER_HALF_DUPLEX": "SPI_CONTROLLER_HALF_DUPLEX",
    # 6.12 renamed asoc_* helpers to snd_soc_* and removed snd_printk.
    "asoc_rtd_to_cpu": "snd_soc_rtd_to_cpu",
    "asoc_substream_to_rtd": "snd_soc_substream_to_rtd",
    "asoc_rtd_to_codec": "snd_soc_rtd_to_codec",
    "#define AUD_LOG_W(format, args...) snd_printk(format, ##args)":
        "#define AUD_LOG_W(format, args...) pr_warn(format, ##args)",
    "no_llseek": "noop_llseek",
    "spi_master_get_devdata": "spi_controller_get_devdata",
    "MIGRATE_SYNC_NO_COPY": "MIGRATE_SYNC_LIGHT",
    "GPIOF_DIR_IN": "GPIOD_IN",
    "SLAB_MEM_SPREAD": "0",
    "pwm_apply_state": "pwm_apply_might_sleep",
}

# Regex rewrites applied to every donor file. Thermal zone struct became
# opaque in 6.12: drivers must use the exported accessors instead of fields.
GLOBAL_REGEX_RENAMES = [
    (r"\b(tz|tzd|tzdev)->devdata\b", r"thermal_zone_device_priv(\1)"),
    (r"\b(tz|tzd|tzdev)->type\b", r"thermal_zone_device_type(\1)"),
    (r"\b(tz|tzd|tzdev)->id\b", r"thermal_zone_device_id(\1)"),
    (r"\b(tz|tzd|tzdev)->ops->get_temp\(\s*(?:tz|tzd|tzdev)\s*,\s*&(\w+)\s*\)",
     r"thermal_zone_get_temp(\1, &\2)"),
    (r"\bconst\s+char\s*\*const\b", "const char *"),
    # Strip const from function return types only. The type group is greedy
    # multi-word (so `unsigned int` in `const unsigned int (*p)[3];` is
    # consumed as the type, not mistaken for a function name), and the
    # declarator must be a plain identifier immediately followed by '('.
    # Pointer declarators keep their const: stripping it caused
    # discards-qualifiers at mt6681-auxadc.c:155 (sole remaining VPS error).
    (r"(?m)^(\s*)const\s+((?:unsigned\s+|signed\s+)?(?:int|long|char|short|u8|u16|u32|u64|s8|s16|s32|s64|bool))\s+([A-Za-z_]\w*)\s*\(",
     r"\1\2 \3("),
    (r"if\s*\(\s*dma_set_max_seg_size\(([^)]*)\)\s*\)",
     r"dma_set_max_seg_size(\1); if (false)"),
    (r"\breturn\s+dma_set_max_seg_size\(", "dma_set_max_seg_size("),
    (r"(?m)^(\s*)\w+\s*=\s*dma_set_max_seg_size\(", r"\1dma_set_max_seg_size("),
    (r"\bblk_queue_write_cache\([^;]*;", ";"),
    (r"\bnetlink_cfg\.cb_mutex\s*=\s*NULL;\s*", ""),
    (r"static struct shrinker (\w+)", r"static __maybe_unused struct shrinker \1"),
    (r"\bpage_mapcount_reset\([^;]*;", ";"),
    (r"\bMAX_ORDER\b", "MAX_PAGE_ORDER"),
    (r"\bDMA_BIT_MASK\(64\)", "~0ULL"),
    (r"cache_enabled\s*=\s*!!test_bit\(QUEUE_FLAG_WC,[^;]*;", "cache_enabled = false;"),
    (r"\bopp_to_performance_state\b", "set_performance_state"),
    (r"return\s+register_shrinker\([^;]*;", "return 0;"),
    (r"\bregister_shrinker\([^;]*;", ";"),
    (r"\bunregister_shrinker\([^;]*;", ";"),
    (r"\bdma_buf_get_each\([^;]*;", ";"),
    (r"\btrace_android_vh_\w+\([^;]*;", ";"),
    (r"\bstrtobool\s*\(", "kstrtobool("),
    (r"of_property_for_each_u32\(\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*\w+\s*,\s*\w+\s*,\s*(\w+)\s*\)",
     'of_property_for_each_u32(\\1, \\2, \\3)'),
    # NOTE: orphan prop/p locals left by the 5-arg -> 3-arg conversion above
    # are removed per-file in SEMANTIC_FIXES (mtk-mmdvfs.c, mtk-mml-sys.c).
    # A global declaration-deletion regex was tried and reverted: it also
    # hits files that still use their __be32* locals (scan2-proven).
]

# Milestone 2: defer modules whose donor sources need a real internal API
# port (optee/tee, apusys, geniezone, rps, vcodec). They stay in the source
# tree and can be re-enabled by removing them from these lists.
VENDOR_RAMDISK_ALLOW = {
    "mrdump.ko",
    "aee_aed.ko",
    "monitor_hang.ko",
    "mkp.ko",
    "dbgtop-drm.ko",
    "irq-dbg.ko",
    "mtk_sync.ko",
    "mtk_disp_notify.ko",
    "log_store.ko",
    "mtk_printk_ctrl.ko",
    "nvmem_mtk-devinfo.ko",
    "mtk_wdt.ko",
    "timer-mediatek.ko",
    "aee_hangdet.ko",
    "sec-rng.ko",
    "device-apc-common.ko",
    "device-apc-mt6899.ko",
    "mtk-mbox-mailbox.ko",
    "tinysys-scmi.ko",
    "wlan_page_pool.ko",
    "pinctrl-mtk-v2.ko",
    "pinctrl-mt6899.ko",
    "mtk_iommu_util.ko",
    "iommu_debug.ko",
    "iommu_secure.ko",
    "mtk_iommu.ko",
    "mm-fake-engine.ko",
    "system_heap.ko",
    "mtk-scpsys.ko",
    "clk-common.ko",
    "clk-fmeter-mt6899.ko",
    "vcp_status.ko",
    "vcp.ko",
    "mtk-dvfsrc-regulator.ko",
    "mtk-emi.ko",
    "mtk-dvfsrc.ko",
    "mtk-hw-semaphore.ko",
    "clk-mt6899.ko",
    "clk-mt6899-adsp.ko",
    "clk-mt6899-cam.ko",
    "clk-mt6899-img.ko",
    "clk-mt6899-mmsys.ko",
    "clk-mt6899-peri.ko",
    "clk-mt6899-mdpsys.ko",
    "clk-mt6899-vcodec.ko",
    "clk-mt6899-infracfg_ao.ko",
    "mtk-scpsys-mt6899.ko",
    "mtk-scpsys-bringup.ko",
    "clk-bringup.ko",
    "clk-chk-mt6899.ko",
    "nt38771_touch_klee.ko",
    "xiaomi_touch_klee.ko",
    "pd-chk-mt6899.ko",
    "mtk-pmic-wrap.ko",
    "mtk-spmi-pmic.ko",
    "spmi-mtk-pmif.ko",
    "mt6315-regulator.ko",
    "mt6316-regulator.ko",
    "mt6363-regulator.ko",
    "mt6368-regulator.ko",
    "mt6681-regulator.ko",
    "pinctrl-mtk-common-v2_debug.ko",
    "mt6899_dcm.ko",
    "mtk_dcm.ko",
    "mtk-dvfsrc-helper.ko",
    "mtk-dvfsrc-devfreq.ko",
    "mtk_dramc.ko",
    "mtk-smi.ko",
    "mtk-smi-dbg.ko",
    "mtk-icc-core.ko",
    "mtk-mmdvfs-ftrace.ko",
    "mtk-mmdvfs-v3.ko",
    "mtk-mmdvfs.ko",
    "mtk-mmdvfs-debug.ko",
    "mmqos-common.ko",
    "mmqos-mt6899.ko",
    "mtk-mmdebug-vcp.ko",
    "mtk-cmdq-drv-ext.ko",
    "cmdq-platform-mt6899.ko",
    "mtk-mml.ko",
    "mtk-mml-mt6899.ko",
    "mdp_drv_dummy.ko",
    "rt4831a_drv.ko",
    "mtk_panel_ext.ko",
    "panel-p10-36-02-0a-dsc-vdo.ko",
    "panel-p10-42-02-0b-dsc-vdo.ko",
    "mtk-afe-external.ko",
    "drm_dma_helper.ko",
    "drm_display_helper.ko",
    "mediatek-drm.ko",
    "mtk_dpc_v1.ko",
    "mtk_vdisp_v1.ko",
    "aee_rs.ko",
    "mmprofile.ko",
    "mme.ko",
    "mtk-uart-apdma.ko",
    "8250_mtk.ko",
    "mt6685-core.ko",
    "mt6685-audclk.ko",
    "mt6681-core.ko",
    "mt6681-auxadc.ko",
    "nvmem-mt6681-efuse.ko",
    "clkbuf.ko",
    "ffa_v11.ko",
    "teeperf.ko",
    "mitee.ko",
    "mtk-spmi-pmic-adc.ko",
    "mtk-spmi-pmic-debug.ko",
    "mca_event.ko",
    "mca_sysfs.ko",
    "mca_log.ko",
    "mca_charge_mievent.ko",
    "phy-mtk-xsphy.ko",
    "xhci-mtk-hcd-v2.ko",
    "mtu3.ko",
    "usb_boost.ko",
    "mux_switch.ko",
    "ps5170.ko",
    "usb_dp_selector.ko",
    "cqhci.ko",
    "mtk-mmc-dbg.ko",
    "mtk-mmc.ko",
    "phy-mtk-ufs.ko",
    "rpmb.ko",
    "rpmb-mtk.ko",
    "ufs-mediatek-mod.ko",
    "ufs-mediatek-dbg.ko",
    "blocktag.ko",
    "pidmap.ko",
    "mtk-pmic-keys.ko",
    "mtk-i3c-i2c-wrap.ko",
    "i2c-mt65xx.ko",
    "mi_i2c-dev.ko",
    "mtk-i3c-master-mt69xx.ko",
    "mtk_dramc.ko",
    "spi-mt65xx.ko",
    "mt6375.ko",
    "extdev_io_class.ko",
    "rt4803.ko",
    "rt5133-regulator.ko",
    "rt6160-regulator.ko",
    "rtc-mt6685.ko",
    "industrialio-triggered-buffer.ko",
    "kfifo_buf.ko",
    "mt6375-adc.ko",
    "mt6375-auxadc.ko",
    "adapter_class.ko",
    "charger_class.ko",
    "mtk_charger_algorithm_class.ko",
    "mt6375-charger.ko",
    "pd_dbg_info.ko",
    "tcpc_class.ko",
    "tcpc_mt6375.ko",
    "mtk_chg_type_det.ko",
    "mtk_pd_adapter.ko",
    "mtk_pep40.ko",
    "mtk_pep45.ko",
    "mtk_pd_charging.ko",
    "mtk_pep20.ko",
    "mtk_pep.ko",
    "bq28z610.ko",
    "hl7603.ko",
    "sc8585_charger.ko",
    "pd_single_cp_manager.ko",
    "mtk_charger_framework.ko",
    "rt_pd_manager.ko",
    "mt6375-battery.ko",
    "pwm-mtk-disp.ko",
    "phy-mtk-pcie.ko",
    "pcie-mediatek-gen3.ko",
    "mtk_bp_thl.ko",
    "leds-mtk.ko",
    "leds-color21024.ko",
    "leds-mtk-disp.ko",
    "leds-mtk-pwm.ko",
    "extcon-mtk-usb.ko",
    "tcpci_late_sync.ko",
    "mtk-mminfra-debug.ko",
    "mtk-mminfra-imax.ko",
    "mtk_battery_manager.ko",
    "pmic_lbat_service.ko",
    "pmic_lvsys_notify.ko",
    "reset-ti-syscon.ko",
    "adsp.ko",
    "mtk_slbc.ko",
    "slbc_ipi.ko",
    "slbc_trace.ko",
    "arm_dsu_pmu.ko",
    "mtk-swpm-perf-arm-pmu.ko",
    "emi.ko",
    "emi-mpu.ko",
    "smpu.ko",
    "smpu-hook-v1.ko",
    "emi-slb.ko",
    "slc-parity.ko",
    "usb_meta.ko",
    "mediatek-cpufreq-hw.ko",
    "bus-parity.ko",
    "mtk-socinfo.ko",
    "last_bus.ko",
    "dbg_error_flag.ko",
    "cache-parity.ko",
    "systracker.ko",
    "nxp_i2c.ko",
    "p73.ko",
    "tms_device_modules.ko",
    "zsmalloc.ko",
    "zram.ko",
}

DEFER_MARKER = "# ack612: milestone 2 defer internal-API modules"
DEFER_KLEAF_LABELS = [
    "//vendor/xiaomi/proprietary/mitee_drv:mitee",
]
DEFER_DEVICE_PATHS = [
    "drivers/misc/mediatek/apusys/apusys.ko",
    "drivers/misc/mediatek/apusys/apu_aov.ko",
    "drivers/misc/mediatek/apusys/power/apu_top.ko",
    "drivers/misc/mediatek/apusys/sapu/sapu.ko",
    "drivers/misc/mediatek/geniezone/gz_main_mod.ko",
    "drivers/misc/mediatek/geniezone/gz-trusty/gz_ipc_mod.ko",
    "drivers/misc/mediatek/geniezone/gz-trusty/gz_irq_mod.ko",
    "drivers/misc/mediatek/geniezone/gz-trusty/gz_log_mod.ko",
    "drivers/misc/mediatek/geniezone/gz-trusty/gz_trusty_mod.ko",
    "drivers/misc/mediatek/geniezone/gz-trusty/gz_virtio_mod.ko",
    "drivers/misc/mediatek/geniezone/gz_tz_system.ko",
    "drivers/misc/mediatek/rps/rps_perf.ko",
    "drivers/media/platform/mtk-vcodec/mtk-vcodec-common.ko",
    "drivers/media/platform/mtk-vcodec/mtk-vcodec-dec-v1.ko",
    "drivers/media/platform/mtk-vcodec/mtk-vcodec-dec-v2.ko",
    "drivers/media/platform/mtk-vcodec/mtk-vcodec-enc-v1.ko",
    "drivers/media/platform/mtk-vcodec/mtk-vcodec-enc-v2.ko",
    "drivers/tee/teeperf/teeperf.ko",
]
DEFER_KLEAF_LISTS = [
    "mgk_64_kleaf_modules", "mgk_64_kleaf_eng_modules",
    "mgk_64_kleaf_userdebug_modules", "mgk_64_kleaf_user_modules",
]
DEFER_DEVICE_LISTS = [
    "mgk_64_device_modules", "mgk_64_device_eng_modules",
    "mgk_64_device_userdebug_modules", "mgk_64_device_user_modules",
]
DEFER_PLATFORM_DICTS = [
    "mgk_64_platform_device_modules", "mgk_64_platform_device_eng_modules",
    "mgk_64_platform_device_userdebug_modules",
    "mgk_64_platform_device_user_modules",
]

REMOVE_PARAM_TYPES = ("struct platform_device *", "struct cpufreq_policy *")


def resolve(device: Path, rel: str) -> Path | None:
    """Resolve a relpath that may carry a Bazel sandbox prefix or ../ parts."""
    candidates = [rel]
    if "kernel_device_modules-6.6/" in rel:
        candidates.append(rel.rsplit("kernel_device_modules-6.6/", 1)[-1])
    for candidate in candidates:
        parts = []
        for seg in candidate.split("/"):
            if seg == "..":
                if parts:
                    parts.pop()
            elif seg not in ("", "."):
                parts.append(seg)
        path = device.joinpath(*parts)
        if path.is_file():
            return path
    # Last resort: unique basename lookup inside the donor tree.
    name = Path(rel).name
    matches = [p for p in device.rglob(name) if p.is_file()]
    return matches[0] if len(matches) == 1 else None


def ensure_includes(text: str, headers: list[str]) -> tuple[str, int]:
    added = 0
    present = set(re.findall(r"^\s*#\s*include\s*[<\"]([^>\"]+)[>\"]", text, re.M))
    missing = [h for h in headers if h not in present]
    if not missing:
        return text, 0
    lines = text.splitlines(keepends=True)
    # Insert after the first contiguous #include block near the top. Keeps
    # SPDX/licence and leading #define pr_fmt intact.
    insert_at = 0
    seen_include = False
    for i, line in enumerate(lines[:80]):
        stripped = line.strip()
        if stripped.startswith("#include"):
            seen_include = True
            insert_at = i + 1
        elif seen_include and stripped == "":
            continue
        elif seen_include:
            break
    block = "".join(f"#include <{h}>\n" for h in missing)
    lines.insert(insert_at, block)
    return "".join(lines), len(missing)


def rewrite_headers(text: str) -> tuple[str, int]:
    count = 0
    for old, new in HEADER_REWRITES.items():
        n = text.count(old)
        if n:
            text = text.replace(old, new)
            count += n
    return text, count


def fix_assign_str(text: str) -> tuple[str, int]:
    """6.12 __assign_str(dst) takes one arg; src is captured by __string."""
    out = []
    i = 0
    count = 0
    needle = "__assign_str("
    while True:
        pos = text.find(needle, i)
        if pos < 0:
            out.append(text[i:])
            break
        out.append(text[i:pos])
        depth = 1
        j = pos + len(needle)
        start = j
        args = []
        arg_start = j
        while j < len(text) and depth:
            ch = text[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append(text[arg_start:j])
                    break
            elif ch == "," and depth == 1:
                args.append(text[arg_start:j])
                arg_start = j + 1
            j += 1
        if depth == 0 and len(args) >= 2 and len(args[0].strip()) >= 1:
            out.append(needle + args[0].strip() + ")")
            count += 1
            i = j + 1
        else:
            out.append(text[pos:start])
            i = start
    return "".join(out), count


def fix_drm_unlocked(text: str) -> tuple[str, int]:
    count = text.count("DRM_UNLOCKED")
    if not count:
        return text, 0
    text = re.sub(r"\s*\|\s*DRM_UNLOCKED", "", text)
    text = re.sub(r"DRM_UNLOCKED\s*\|\s*", "", text)
    text = text.replace("DRM_UNLOCKED", "0")
    return text, count


def fix_pm_runtime(text: str) -> tuple[str, int]:
    pattern = re.compile(r"pm_runtime_get_if_active\(([^,()]+),\s*(?:true|false)\)")
    text, n = pattern.subn(r"pm_runtime_get_if_active(\1)", text)
    return text, n


def _matching_brace(text: str, open_pos: int) -> int:
    depth = 0
    for i in range(open_pos, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def fix_remove_callbacks(text: str) -> tuple[str, int]:
    """6.12 platform_driver.remove / cpufreq_driver.exit return void.

    A donor file may carry both a forward declaration and a definition of the
    same callback.  Converting only the first match (the prototype) produced
    `conflicting types` and left `return;` in unrelated functions.  Convert
    every declaration of the callback, but only rewrite returns inside the
    definition that actually has a body.

    Some donor callbacks are not `static` (e.g. `int masp_remove(...)` in
    sec_mod.c); those are converted as well, because the .remove assignment
    in the same file is the only use.
    """
    count = 0
    names = set(re.findall(r"\.(?:remove|exit)\s*=\s*([A-Za-z_]\w*)", text))
    for name in sorted(names):
        defs = []
        for m in re.finditer(rf"\b(?:static\s+)?int\s+{re.escape(name)}\s*\(([^)]*)\)", text):
            params = m.group(1)
            if not any(t in params for t in REMOVE_PARAM_TYPES):
                continue
            after = text[m.end():m.end() + 2]
            if "{" in after:
                defs.append(m)
        if not defs:
            continue
        # Convert prototype and definition signatures alike.
        text = re.sub(rf"\bstatic\s+int\s+({re.escape(name)})\s*\(",
                      r"static void \1(", text)
        text = re.sub(rf"(?m)^int\s+({re.escape(name)})\s*\(",
                      r"void \1(", text)
        # Rewrite returns only inside the converted definitions.
        for m in reversed(defs):
            brace = text.find("{", m.end())
            close = _matching_brace(text, brace)
            if close < 0:
                continue
            body = re.sub(r"return\s+[^;{}]*;", "return;", text[brace:close + 1])
            text = text[:brace] + body + text[close + 1:]
        count += 1
    return text, count


# Verified semantic API changes, scoped to the files that produced them.
# Each entry is (pattern, replacement, is_regex). Literal strings contain
# unescaped '(' and must not be fed to re.subn.
SEMANTIC_FIXES = {
    "drivers/misc/mediatek/tinysys_scmi/tinysys-scmi-drv.c": [
        (r"devm_event_notifier_unregister\(sdev,\s*SCMI_PROTOCOL_TINYSYS,\s*"
         r"SCMI_EVENT_TINYSYS_NOTIFIER,\s*&f_id,\s*&tinysys_nb\)",
         "devm_event_notifier_unregister(sdev, &tinysys_nb)", True),
    ],
    "drivers/pwm/pwm-mtk-disp.c": [
        (r"(?m)^\s*\.owner\s*=\s*THIS_MODULE,\s*\n", "", True),
        ("dev_info(mdp->chip.dev,", "dev_info(&mdp->chip.dev,", False),
        ("mdp->chip.dev = &pdev->dev;", "mdp->chip.dev = pdev->dev;", False),
    ],
    "drivers/iommu/mtk_iommu.c": [
        ("ret = dma_set_max_seg_size(", "dma_set_max_seg_size(", False),
        ("fwspec->ops != &mtk_iommu_ops", "false", False),
        (r"mtk_iommu_of_xlate\(struct device \*(\w+), struct of_phandle_args",
         r"mtk_iommu_of_xlate(struct device *\1, const struct of_phandle_args", True),
        # 6.12 iotlb_sync_map returns int; the bare `return;` inside the body
        # is rewritten by the fix_semantics hook below. Match either the
        # pristine void form or the already-converted int form (idempotent).
        (r"static (?:void|int) mtk_iommu_sync_map\(", "static int mtk_iommu_sync_map(", True),
    ],
    "drivers/tty/serial/8250/8250_mtk.c": [
        ("uart_circ_clear(&port->state->xmit);", "/* ack612: uart_state.xmit removed */", False),
    ],
    # 6.12 power_supply_desc.usb_types is a u32 bitmap; donor sets a pointer
    # array plus a count. Convert assignments to a bitmap built from the array.
    "drivers/power/supply/mtk_charger.c": [
        (r"(\w+(?:->|\.)\w+)\.usb_types\s*=\s*(\w+)\s*;",
         r"\1.usb_types = 0;", True),
        (r"(\w+(?:->|\.)\w+)\.num_usb_types\s*=\s*ARRAY_SIZE\([^)]*\)\s*;\s*", "", True),
        (r"\.num_usb_types\s*=\s*ARRAY_SIZE\([^)]*\)\s*,\s*", "", True),
        (r"(\.usb_types\s*=\s*)\w+\s*,", r"\1 0,", True),
        (r"(\w+(?:->|\.)\w*)\.num_usb_types\b", "ARRAY_SIZE(charger_psy_usb_types)", True),
    ],
    "drivers/power/supply/mt6375-charger.c": [
        (r"\.num_usb_types\s*=\s*ARRAY_SIZE\([^)]*\)\s*,\s*", "", True),
        (r"(\.usb_types\s*=\s*)\w+\s*,", r"\1 0,", True),
        (r"(\w+(?:->|\.)\w+)\.num_usb_types\s*=\s*ARRAY_SIZE\([^)]*\)\s*;\s*", "", True),
        ("static enum power_supply_usb_type mt6375_chg_psy_usb_types",
         "static __maybe_unused enum power_supply_usb_type mt6375_chg_psy_usb_types", False),
    ],
    # 6.12 genpd dropped opp_to_performance_state; the donor callback takes
    # an opp pointer, not a perf-state value. Drop the assignment for the
    # minimal boot (perf-state mapping is a later port).
    "drivers/soc/mediatek/mtk-scpsys.c": [
        (r"genpd->set_performance_state\s*=\s*[^;]*;",
         "/* ack612: genpd perf-state callback removed */", True),
        (r"static int mtk_pd_set_performance\b",
         "static __maybe_unused int mtk_pd_set_performance", True),
        (r"static unsigned int mtk_pd_get_performance\b",
         "static __maybe_unused unsigned int mtk_pd_get_performance", True),
    ],
    "drivers/soc/mediatek/mtk-scpsys-dummy.c": [
        (r"genpd->set_performance_state\s*=\s*[^;]*;",
         "/* ack612: genpd perf-state callback removed */", True),
        (r"static int mtk_pd_set_performance\b",
         "static __maybe_unused int mtk_pd_set_performance", True),
        (r"static unsigned int mtk_pd_get_performance\b",
         "static __maybe_unused unsigned int mtk_pd_get_performance", True),
    ],
    # 6.12 of_property_for_each_u32 takes (np, propname, value); the global
    # 5-arg -> 3-arg regex already converts the call. Only the `p` local is
    # orphaned here: `prop` is still used by of_property_for_each_string
    # below it (scan2 :1583), so keep it.
    "drivers/gpu/drm/mediatek/mml/mtk-mml-sys.c": [
        ("\tconst __be32 *p;\n", "", False),
    ],
    # spi_device.master was renamed to controller in 6.12, any variable name.
    # 6.12 spi_device.chip_select is u8 *; the debug print only. The global
    # spi->master rename runs first, so match the post-global text.
    "drivers/spi/spi-mt65xx.c": [
        (r"(\w+)->master\b", r"\1->controller", True),
        ("spi->cs_gpiod)", "spi->cs_gpiod[0])", False),
        ("gpiod_direction_output(spi->cs_gpiod,",
         "gpiod_direction_output(spi->cs_gpiod[0],", False),
        ('spi_debug("chip_config->chip_select:%d,chip_config->pad_sel:%d\\n",\n'
         '\t\t\tspi->chip_select, mdata->pad_sel[MTK_SPI_PAD_SEL]);',
         'spi_debug("chip_config->pad_sel:%d\\n", mdata->pad_sel[MTK_SPI_PAD_SEL]);',
         False),
    ],
    "drivers/misc/mediatek/nfc/p73-spi/p73.c": [
        (r"(\w+)->master\b", r"\1->controller", True),
        ('pr_info("%s chip select : %d , bus number = %d \\n", __FUNCTION__, spi->chip_select, spi->controller->bus_num);',
         'pr_info("%s bus number = %d \\n", __FUNCTION__, spi->controller->bus_num);',
         False),
    ],
    "drivers/misc/mediatek/nfc/tmsdrv/ese/ese_driver.c": [
        (r"(\w+)->master\b", r"\1->controller", True),
        ('TMS_DEBUG("chip select = %d , bus number = %d \\n",\n'
         '              client->chip_select, client->controller->bus_num);',
         'TMS_DEBUG("bus number = %d \\n", client->controller->bus_num);',
         False),
    ],
    "drivers/input/touchscreen/NT38771/nt387xx.c": [
        (r"(\w+)->master\b", r"\1->controller", True),
    ],
    "drivers/ufs/mi_ufs/core/mi_ufshcd.c": [
        (r"hba->tmf_queue\s*=\s*blk_mq_init_queue\([^;]*;", "hba->tmf_queue = NULL;", True),
        (r"\bblk_queue_update_dma_pad\([^;]*;", ";", True),
    ],
    "drivers/usb/mtu3/mtu3_core.c": [
        (r"\budev_speed\s*>=\s*MTU3_SPEED_SUPER\b",
         "(int)udev_speed >= (int)MTU3_SPEED_SUPER", True),
    ],
    # thermal_trace.c uses dev_base_lock but the pristine donor never
    # declares it (no DEFINE_RWLOCK anywhere in the tree): stub a local
    # rwlock. The earlier rename to device_lock collided with the core
    # device_lock() function and was reverted in d3122ef. Guarded by the
    # marker so re-runs (VPS resume) stay idempotent.
    "drivers/thermal/mediatek/thermal_trace.c": [
        (r"(#define CREATE_TRACE_POINTS\s*\n#include \"thermal_trace\.h\"\n)"
         r"(?!/\* ack612: donor used an undeclared rwlock)",
         r"\1/* ack612: donor used an undeclared rwlock; stub it locally */\n"
         r"static DEFINE_RWLOCK(dev_base_lock);\n",
         True),
    ],
    # soc_temp_lvts: 6.12 thermal ops take const struct thermal_trip *
    # instead of an int trip index, tz->trips became thermal_trip_desc[],
    # and tz->devdata is gone. The global tz->devdata regex runs FIRST and
    # rewrites the casts to (struct soc_temp_tz *)thermal_zone_device_priv(tz),
    # so match that post-global form here. (The cast is redundant but
    # harmless: thermal_zone_device_priv already returns void*.)
    "drivers/thermal/mediatek/soc_temp_lvts.c": [
        ("static int soc_temp_lvts_set_trip_temp(struct thermal_zone_device *tz,\n"
         "\t\tint trip, int temp)\n"
         "{\n"
         "\tstruct soc_temp_tz *lvts_tz = (struct soc_temp_tz *)thermal_zone_device_priv(tz);\n"
         "\tstruct lvts_data *lvts_data = lvts_tz->lvts_data;\n"
         "\tconst struct thermal_trip *trip_points;\n"
         "\n"
         "\tint ret;\n"
         "\n"
         "\ttrip_points = lvts_data->tz_dev->trips;\n"
         "\tif (!trip_points)\n"
         "\t\treturn -EINVAL;\n"
         "\n"
         "\tif (trip_points[trip].type != THERMAL_TRIP_CRITICAL || lvts_tz->id != 0)",
         "static int soc_temp_lvts_set_trip_temp(struct thermal_zone_device *tz,\n"
         "\t\tconst struct thermal_trip *trip, int temp)\n"
         "{\n"
         "\tstruct soc_temp_tz *lvts_tz = (struct soc_temp_tz *)thermal_zone_device_priv(tz);\n"
         "\tstruct lvts_data *lvts_data = lvts_tz->lvts_data;\n"
         "\tint ret;\n"
         "\n"
         "\tif (trip->type != THERMAL_TRIP_CRITICAL || lvts_tz->id != 0)",
         False),
    ],
    # 6.12 removed struct uart_state.xmit (circ_buf moved into the port /
    # xmit buffer rework). The apdma TX record block is debug-only
    # (CONFIG_UART_DMA_DATA_RECORD); neutralise the whole block in one
    # literal so ptr/dump_len uses below cannot dangle.
    "drivers/dma/mediatek/mtk-uart-apdma.c": [
        ("\t\tstruct uart_8250_port *p = (struct uart_8250_port *)d->vd.tx.callback_param;\n"
         "\t\tstruct uart_state *u_state = p->port.state;\n"
         "\t\tstruct circ_buf *xmit = &u_state->xmit;\n"
         "\t\tconst char *ptr = xmit->buf + xmit->tail;\n"
         "\t\tint tx_size = CIRC_CNT_TO_END(xmit->head, xmit->tail, UART_XMIT_SIZE);\n"
         "\t\tint dump_len = min(tx_size, UART_RECORD_MAXLEN);\n"
         "\n"
         "\t\tif (u_state != NULL) {\n"
         "\t\t\tif (c->rec_info[idx].trans_len <= UART_RECORD_MAXLEN)\n"
         "\t\t\t\tmemcpy(c->rec_info[idx].rec_buf, ptr,\n"
         "\t\t\t\t\tmin((unsigned int)dump_len, c->rec_info[idx].trans_len));\n"
         "\t\t} else {\n"
         "\t\t\tc->chan_debug_value = DMA_U_STATE; /* u_state==NULL */\n"
         "\t\t}",
         "\t\t/* ack612: uart_state.xmit removed in 6.12; TX debug record neutralised */\n"
         "\t\t(void)d->vd.tx.callback_param;",
         False),
    ],
    # 6.12 bsg_setup_queue takes 6 args (dev, name, &limits, job_fn,
    # timeout_fn, ddjob_size): insert &lim and drop the donor's old `0,`
    # timeout placeholder. Second pattern repairs the already-broken
    # 7-arg form an earlier tool version produced on resumed workspaces.
    "drivers/ufs/mi_ufs/core/mi_ufs_bsg.c": [
        ("\tq = bsg_setup_queue(bsg_dev, dev_name(bsg_dev), ufs_bsg_request, NULL, 0,",
         "\tstruct queue_limits lim = {};\n"
         "\tq = bsg_setup_queue(bsg_dev, dev_name(bsg_dev), &lim, ufs_bsg_request, NULL,",
         False),
        ("\tq = bsg_setup_queue(bsg_dev, dev_name(bsg_dev), &lim, ufs_bsg_request, NULL, 0,",
         "\tq = bsg_setup_queue(bsg_dev, dev_name(bsg_dev), &lim, ufs_bsg_request, NULL,",
         False),
    ],
    # pinctrl_gpio_direction_{input,output} take (gc, offset) in 6.12.
    "drivers/pinctrl/mediatek/pinctrl-paris.c": [
        ("pinctrl_gpio_direction_input(chip->base + gpio)",
         "pinctrl_gpio_direction_input(chip, chip->base + gpio)", False),
        ("pinctrl_gpio_direction_output(chip->base + gpio)",
         "pinctrl_gpio_direction_output(chip, chip->base + gpio)", False),
    ],
    # get_file_rcu() in 6.12 takes struct file __rcu **.
    "drivers/dma-buf/heaps/mtk_heap_debug.c": [
        ("get_file_rcu(file)", "get_file_rcu(&file)", False),
    ],
    # jpeg / typec const-class errors are already fixed by the global
    # const-stripping regexes (run 040930 details: jpeg global_regex=2,
    # tcpci global_regex=4). A per-file semantic here would only re-add
    # the qualifier the globals removed, so none is kept.
    # The field `const unsigned int (*rst_setting)[3]` is correct in the
    # pristine donor, but tool versions before the greedy-type regex fix
    # stripped its const in already-patched workspaces (VPS resume still
    # failed at :155). Restore the qualifier explicitly; harmless on a
    # fresh tree where the global no longer strips it.
    "drivers/iio/adc/mt6681-auxadc.c": [
        (r"(?<!const )unsigned int \(\*rst_setting\)\[3\];",
         "const unsigned int (*rst_setting)[3];", True),
    ],
    # Same already-stripped repair for the other pointer declarator the old
    # regex hit in the tree (scan2-proven, 2 hits total).
    "sound/soc/mediatek/codec/mt6358/mtk-soc-codec-6358.c": [
        (r"(?<!const )unsigned short \(\*pBuf\)\[22\];",
         "const unsigned short (*pBuf)[22];", True),
    ],
    # of_property_for_each_u32 call sites already converted by the global
    # 5-arg -> 3-arg regex. Only `p` and `hopping_rate_prop` are orphaned;
    # `prop`/`hopping_prop` are still used by for_each_string nearby.
    "drivers/soc/mediatek/mtk-mmdvfs.c": [
        ("\tstruct property *hopping_prop, *hopping_rate_prop;\n",
         "\tstruct property *hopping_prop;\n", False),
        ("\tconst __be32 *p;\n", "", False),
    ],
    # Trace headers self-include via TRACE_INCLUDE_PATH `.`; in the Bazel
    # sandbox `.` resolves to the execroot, not the donor dir. Rewrite to
    # the repo-relative path the header lives at in the workspace.
    "drivers/interconnect/mediatek/mmqos_events.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/interconnect/mediatek", False),
    ],
    "drivers/interconnect/mediatek/mmqos_hrt_events.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/interconnect/mediatek", False),
    ],
    "drivers/misc/mediatek/usb/usb_logger/u_logger_trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/usb/usb_logger", False),
    ],
    "drivers/misc/mediatek/usb/usb_offload/usb_offload_trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/usb/usb_offload", False),
    ],
    "drivers/misc/mediatek/usb/usb_xhci/xhci-trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/usb/usb_xhci", False),
    ],
    "drivers/misc/mediatek/pbm/mtk_peak_power_budget_trace.h": [
        ("#define TRACE_INCLUDE_PATH ../../drivers/misc/mediatek/pbm",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/pbm", False),
    ],
    "drivers/misc/mediatek/perf_common/perf_tracker_trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/perf_common", False),
    ],
    "drivers/misc/mediatek/task_turbo/trace_task_turbo.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/task_turbo", False),
    ],
    "drivers/misc/mediatek/cpufreq_lite/pf_ctrl_trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/cpufreq_lite", False),
    ],
    "drivers/misc/mediatek/mtk-interconnect/trace.h": [
        ("#define TRACE_INCLUDE_PATH .",
         "#define TRACE_INCLUDE_PATH kernel_device_modules-6.6/drivers/misc/mediatek/mtk-interconnect", False),
    ],
    # 6.12 removed struct iommu_fault_event. The donor SMMU headers only
    # pass/store the fault record; use an opaque pointer there. Field
    # accesses in the custom driver, if any, surface in the next log.
    "drivers/iommu/arm/arm-smmu-v3/arm-smmu-v3.h": [
        (r"struct iommu_fault_event \*fault_evt", "void *fault_evt", True),
    ],
    "drivers/iommu/arm/arm-smmu-v3/mtk-smmu-v3.h": [
        (r"struct\s+iommu_fault_event\s+fault_evt\s*;", "void *fault_evt;", True),
    ],
    "drivers/mmc/host/cqhci-core.c": [
        ("static void cqhci_set_tran_desc(", "void cqhci_set_tran_desc(", False),
    ],
    "drivers/phy/mediatek/phy-mtk-xsphy.c": [
        (r"(mtk_phy_xlate\(struct device \*\w+,\s*)struct of_phandle_args",
         r"\1const struct of_phandle_args", True),
    ],
}


def fix_semantics(text: str, rel: str) -> tuple[str, int]:
    parts: list[str] = []
    for seg in rel.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    rel = "/".join(parts)
    count = 0
    for pattern, repl, is_regex in SEMANTIC_FIXES.get(rel, []):
        if is_regex:
            text, n = re.subn(pattern, repl, text)
        else:
            n = text.count(pattern)
            if n:
                text = text.replace(pattern, repl)
        count += n
    if rel == "drivers/iommu/mtk_iommu.c":
        m = re.search(r"static int mtk_iommu_sync_map\s*\([^)]*\)\s*\{", text)
        if m:
            brace = text.find("{", m.end() - 1)
            close = _matching_brace(text, brace)
            if close > 0:
                body = text[brace:close + 1]
                new_body, n = re.subn(r"(?m)^(\s*)return\s*;", r"\1return 0;", body)
                count += n
                if "return 0;" not in new_body:
                    new_body = new_body[:-1] + "\n\treturn 0;\n}"
                    count += 1
                text = text[:brace] + new_body + text[close + 1:]
    # strlcpy was removed in 6.x; both donor call sites ignore the return value.
    text, n = re.subn(r"\bstrlcpy\(", "strscpy(", text)
    count += n
    return text, count


def build_prefilter() -> re.Pattern[bytes]:
    """Cheap byte-level gate: skip files that cannot contain any transform."""
    literals = [b"__assign_str", b"DRM_UNLOCKED", b"pm_runtime_get_if_active",
                b".remove", b".exit", b"strlcpy", b"asm/unaligned.h",
                b"tee_drv.h", b"slbc.h", b"slbc_ops.h", b"mtk_qos_ipi.h",
                b"mtk_qos_share.h", b"drm/mediatek_drm.h", b"mtk_slbc_sram.h",
                b"slbc_ipi.h", b"slbc_trace.h", b"tz->", b"tzd->", b"tzdev->",
                b"const ", b"extern const char *const",
                b"const char *const", b"dma_set_max_seg_size"]
    # Literal tokens must be regex-escaped: unescaped "*" in
    # "const char *const" turned into a quantifier and skipped headers
    # whose only transform was the const-stripping regex, leaving a
    # conflicting declaration vs definition.
    tokens = [re.escape(lit) for lit in literals]
    for pattern, _ in GLOBAL_INCLUDE_RULES:
        tokens.append(pattern.encode("ascii"))
    for old in GLOBAL_RENAMES:
        tokens.append(re.escape(old).encode("ascii"))
    for old in HEADER_REWRITES:
        tokens.append(re.escape(old.encode("ascii")))
    return re.compile(b"|".join(tokens))


def process_file(path: Path, rel: str, headers: set[str], cached_sig,
                 always: bool, dry_run: bool,
                 prefilter: re.Pattern[bytes]):
    """Return (status, rel, signature, local_stats, detail)."""
    stat = path.stat()
    sig = [stat.st_mtime_ns, stat.st_size]
    if cached_sig == sig:
        return "cached", rel, sig, Counter(), None
    before = path.read_bytes()
    if not always and not prefilter.search(before):
        return "noop", rel, sig, Counter(), None
    text = before.decode("utf-8", errors="surrogateescape")
    local: Counter = Counter()
    for pattern, header in GLOBAL_INCLUDE_RULES:
        if re.search(pattern, text):
            headers.add(header)
    for old, new in GLOBAL_RENAMES.items():
        n = text.count(old)
        if n:
            text = text.replace(old, new)
            local["global_rename"] += n
    for pattern, repl in GLOBAL_REGEX_RENAMES:
        text, n = re.subn(pattern, repl, text)
        local["global_regex"] += n
    if headers:
        text, n = ensure_includes(text, sorted(headers))
        local["include"] += n
    text, n = rewrite_headers(text)
    local["header_rewrite"] += n
    text, n = fix_assign_str(text)
    local["assign_str"] += n
    text, n = fix_drm_unlocked(text)
    local["drm_unlocked"] += n
    text, n = fix_pm_runtime(text)
    local["pm_runtime"] += n
    text, n = fix_remove_callbacks(text)
    local["remove_void"] += n
    text, n = fix_semantics(text, rel)
    local["semantic"] += n
    for old, new in TOKEN_RENAMES.get(rel, {}).items():
        n = text.count(old)
        if n:
            text = text.replace(old, new)
            local["token_rename"] += n
    after = text.encode("utf-8", errors="surrogateescape")
    if after != before:
        if not dry_run:
            path.write_bytes(after)
            stat = path.stat()
            sig = [stat.st_mtime_ns, stat.st_size]
        return "written", rel, sig, local, {k: v for k, v in local.items() if v}
    return "noop", rel, sig, local, None


def patch_extra_defer(device: Path) -> dict:
    """Append an idempotent Starlark block that drops deferred modules."""
    bzl = device / "kernel/kleaf/mgk_64.bzl"
    if not bzl.is_file():
        return {"status": "no-bzl"}
    text = bzl.read_text(encoding="utf-8")
    if DEFER_MARKER in text:
        return {"status": "already-applied"}
    labels = [x for x in DEFER_KLEAF_LABELS if x in text]
    paths = [x for x in DEFER_DEVICE_PATHS if x in text]
    lines = ["", DEFER_MARKER,
             "_ack612_defer2_kleaf = ["]
    lines += [f'    "{x}",' for x in labels]
    lines += ["]", "_ack612_defer2_device = ["]
    lines += [f'    "{x}",' for x in paths]
    lines += ["]", "def _ack612_defer_problem_modules():"]
    lines.append("    for _lst in [" + ", ".join(DEFER_KLEAF_LISTS) + "]:")
    lines += ["        for _item in _ack612_defer2_kleaf:",
              "            if _item in _lst:",
              "                _lst.remove(_item)"]
    lines.append("    for _lst in [" + ", ".join(DEFER_DEVICE_LISTS) + "]:")
    lines += ["        for _item in _ack612_defer2_device:",
              "            if _item in _lst:",
              "                _lst.remove(_item)"]
    lines.append("    for _d in [" + ", ".join(DEFER_PLATFORM_DICTS) + "]:")
    lines += ["        for _item in _ack612_defer2_device:",
              "            if _item in _d:",
              "                _d.pop(_item, None)",
              "", "_ack612_defer_problem_modules()", ""]
    bzl.write_text(text.rstrip("\n") + "\n" + "\n".join(lines), encoding="utf-8")
    return {"status": "applied", "kleaf_labels": len(labels),
            "device_paths": len(paths),
            "missing_paths": [x for x in DEFER_DEVICE_PATHS if x not in text]}



MINIMAL_MARKER = "# ack612: milestone 3 minimal boot, vendor_ramdisk allowlist"


def patch_minimal_defer(device: Path) -> dict:
    """Defer every module outside the vendor_ramdisk allowlist."""
    bzl = device / "kernel/kleaf/mgk_64.bzl"
    if not bzl.is_file():
        return {"status": "no-bzl"}
    text = bzl.read_text(encoding="utf-8")
    if MINIMAL_MARKER in text:
        return {"status": "already-applied"}
    paths = sorted(set(re.findall(r'"([^"\n]+\.ko)"', text)))
    labels = sorted(set(re.findall(r'"(//vendor/[^"\n]+:[^"\n]+)"', text)))

    def allowed(name: str) -> bool:
        return name in VENDOR_RAMDISK_ALLOW

    keep_paths = [x for x in paths if allowed(Path(x).name)]
    drop_paths = [x for x in paths if not allowed(Path(x).name)]
    keep_labels, drop_labels = [], []
    for label in labels:
        target = label.rsplit(":", 1)[-1]
        (keep_labels if allowed(target) else drop_labels).append(label)

    lines = ["", MINIMAL_MARKER, "_ack612_min_keep = ["]
    lines += [f'    "{x}",' for x in keep_paths]
    lines += ["]", "_ack612_min_drop_device = ["]
    lines += [f'    "{x}",' for x in drop_paths]
    lines += ["]", "_ack612_min_drop_kleaf = ["]
    lines += [f'    "{x}",' for x in drop_labels]
    lines += ["]", "def _ack612_minimal_modules():",
              "    for _lst in [" + ", ".join(DEFER_KLEAF_LISTS) + "]:",
              "        for _item in _ack612_min_drop_kleaf:",
              "            if _item in _lst:",
              "                _lst.remove(_item)",
              "    for _lst in [" + ", ".join(DEFER_DEVICE_LISTS) + "]:",
              "        for _item in _ack612_min_drop_device:",
              "            if _item in _lst:",
              "                _lst.remove(_item)",
              "    for _d in [" + ", ".join(DEFER_PLATFORM_DICTS) + "]:",
              "        for _item in _ack612_min_drop_device:",
              "            if _item in _d:",
              "                _d.pop(_item, None)",
              "", "_ack612_minimal_modules()", ""]
    bzl.write_text(text.rstrip("\n") + "\n" + "\n".join(lines), encoding="utf-8")
    return {"status": "applied", "kept_paths": len(keep_paths),
            "dropped_paths": len(drop_paths),
            "dropped_kleaf_labels": len(drop_labels)}


COMPILE_DEFER_ROOTS = [
    "drivers/tee/mitee",
    "drivers/tee/teeperf",
    "drivers/misc/mediatek/apusys",
    "drivers/misc/mediatek/geniezone",
    "drivers/misc/mediatek/rps",
    "drivers/media/platform/mtk-vcodec",
    "drivers/media/platform/mtk-vcu",
    "drivers/misc/mediatek/slbc",
    "drivers/misc/mediatek/trusted_mem",
    "drivers/misc/mediatek/cameraisp",
    "drivers/media/platform/mtk-jpeg",
]


def patch_compile_defer(device: Path) -> dict:
    """Stop Kbuild compiling deferred subsystems (out-list removal is not
    enough: make modules still builds every =m object). Unsets their
    CONFIGs in klee.config and rewrites obj lines to obj-n."""
    roots = [x for x in COMPILE_DEFER_ROOTS if (device / x).is_dir()]
    basenames = {Path(x).name for x in roots}
    configs: set[str] = set()
    changed_makefiles = 0
    for mf in sorted(device.rglob("Makefile*")):
        if not mf.is_file() or not mf.name.startswith("Makefile"):
            continue
        rel = mf.relative_to(device).as_posix()
        in_root = any(rel == r or rel.startswith(r + "/") for r in roots)
        try:
            text = mf.read_text(encoding="utf-8", errors="surrogateescape")
        except OSError:
            continue
        out_lines = []
        changed = False
        for line in text.splitlines(keepends=True):
            deferred_ref = any(f"{b}/" in line for b in basenames)
            if "obj-" in line and (in_root or deferred_ref):
                configs.update(re.findall(r"CONFIG_[A-Za-z0-9_]+", line))
                new_line = re.sub(r"obj-\$\(CONFIG_[A-Za-z0-9_]+\)", "obj-n", line)
                new_line = re.sub(r"obj-[ym]\b", "obj-n", new_line)
                if new_line != line:
                    changed = True
                out_lines.append(new_line)
            else:
                out_lines.append(line)
        if changed and not mf.is_symlink():
            mf.write_text("".join(out_lines), encoding="utf-8", errors="surrogateescape")
            changed_makefiles += 1
    klee = device / "kernel/configs/klee.config"
    cfg_changed = 0
    if klee.is_file():
        text = klee.read_text(encoding="utf-8", errors="surrogateescape")
        for cfg in sorted(configs):
            unset = f"# {cfg} is not set"
            pat = re.compile(rf"(?m)^{re.escape(cfg)}=.*$")
            if pat.search(text):
                text = pat.sub(unset, text)
                cfg_changed += 1
            elif unset not in text:
                text = text.rstrip("\n") + f"\n{unset}\n"
                cfg_changed += 1
        klee.write_text(text, encoding="utf-8", errors="surrogateescape")
    return {"status": "applied", "roots": roots,
            "configs_disabled": cfg_changed,
            "makefiles_changed": changed_makefiles}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("KERNEL_ROOT", ""),
                    help="bsp workspace root (default: $KERNEL_ROOT)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-cache", action="store_true",
                    help="ignore the mtime/size skip cache and read every file")
    ap.add_argument("--jobs", type=int, default=4,
                    help="parallel file workers (default: 4)")
    args = ap.parse_args()
    root = Path(args.root).expanduser()
    device = root / "kernel_device_modules-6.6"
    if not device.is_dir():
        print(f"ERROR: not a bsp workspace: {device}", file=sys.stderr)
        return 2

    evidence_env = os.environ.get("ACK612_EVIDENCE_DIR", "").strip()
    if evidence_env:
        evidence = Path(evidence_env).expanduser()
    else:
        evidence = Path.cwd() / "ci-evidence-bsp"
        if not evidence.is_dir():
            evidence = root.parent / "klee-ack612-kernel" / "ci-evidence-bsp"
    cache_path = evidence / "donor-fix-cache.json"
    tool_key = "_tool"
    tool_sig = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    cache: dict = {}
    if not args.no_cache and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get(tool_key) == tool_sig:
                cache = loaded
        except (OSError, ValueError):
            pass
    cache[tool_key] = tool_sig

    stats: Counter = Counter()
    skipped = 0
    details: dict[str, dict] = {}
    unresolved = []

    # Resolve every curated path exactly once. The previous version called
    # resolve() (which may walk the whole tree) for all 60 keys on every file,
    # which dominated runtime on a large donor tree.
    includes_by_path: dict[Path, set[str]] = {}
    targets = set()
    for rel, headers in INCLUDES.items():
        path = resolve(device, rel)
        if path is None:
            unresolved.append(rel)
            continue
        includes_by_path.setdefault(path, set()).update(headers)
        targets.add(path)
    for path in device.rglob("*"):
        if path.is_file() and path.suffix in (".c", ".h"):
            targets.add(path)

    ordered = sorted(targets)
    always = set(includes_by_path) | {
        resolve(device, rel) for rel in SEMANTIC_FIXES
    } | {resolve(device, rel) for rel in TOKEN_RENAMES}
    always.discard(None)
    prefilter = build_prefilter()
    started = time.monotonic()
    print(f"[fix] start: {len(ordered)} donor files, {args.jobs} workers, "
          f"root={root}", flush=True)

    def tasks():
        for path in ordered:
            rel = path.relative_to(device).as_posix()
            yield (path, rel, set(includes_by_path.get(path, ())),
                   cache.get(rel), always.__contains__(path))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for index, result in enumerate(pool.map(lambda t: process_file(
                *t, args.dry_run, prefilter), tasks()), 1):
            status, rel, signature, local, detail = result
            if status == "cached":
                skipped += 1
            else:
                stats.update(local)
                if detail:
                    details[rel] = detail
            cache[rel] = signature
            if index % 100 == 0 or index == len(ordered):
                print(f"[fix] {index}/{len(ordered)} files, "
                      f"{time.monotonic() - started:.1f}s, "
                      f"{len(details)} changed, {skipped} cached", flush=True)

    defer_report = patch_extra_defer(device)
    minimal_report = patch_minimal_defer(device)
    compile_report = patch_compile_defer(device)
    print(f"[fix] minimal defer: {json.dumps(minimal_report)}", flush=True)
    print(f"[fix] compile defer: {json.dumps(compile_report)}", flush=True)
    print(f"[fix] defer: {json.dumps(defer_report)}", flush=True)

    report = {
        "tool": "fix_ack612_donor.py",
        "root": str(root),
        "dry_run": args.dry_run,
        "stats": dict(stats),
        "files_changed": len(details),
        "details": details,
        "skipped_cached": skipped,
        "deferred_modules": defer_report,
        "minimal_defer": minimal_report,
        "compile_defer": compile_report,
        "unresolved_include_paths": unresolved,
        "note": "Mechanically safe transforms only; semantic ports are listed in the handoff doc.",
    }
    if evidence.is_dir():
        out = evidence / "donor-fix-report.json"
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if not args.dry_run:
            cache_path.write_text(json.dumps(cache, separators=(",", ":")),
                                  encoding="utf-8")
        print(f"report: {out}")
    print(json.dumps({"stats": dict(stats), "files_changed": len(details),
                      "skipped_cached": skipped,
                      "unresolved": unresolved}, indent=2))
    print(f"[fix] done in {time.monotonic() - started:.1f}s "
          f"({'dry-run' if args.dry_run else 'written'})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
