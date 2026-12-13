# ACK 6.12 donor source fix batch (VPS run 20261213-013933)

## Evidence

`ci-evidence-bsp/build-command.log` from the VPS run at `bf18901`: 718
`error:` lines after `--jobs=192 --make_jobs=192` exposed many donor files at
once. `milestones.json`: policy/bootstrap/repo-init/sync/repo-sync/patch/
preflight = success, build = failed, collect = not-run. `error-summary.txt` is
interleaved because 192 parallel `make` processes wrote to one stream; the
per-file grouping below comes from parsing `build-command.log` directly.

## Root-cause classes

| Class | Approx. lines | Fix |
| --- | --- | --- |
| `struct platform_device` / `spi_master` incomplete, `platform_*` / `of_*` / `vmalloc` undeclared | 300+ | missing includes; `tools/fix_ack612_donor.py` injects a curated header per file |
| `.remove` int -> void for `platform_driver` / `cpufreq_driver` | 60 | `tools/fix_ack612_donor.py` converts only callbacks whose param is `struct platform_device *` or `struct cpufreq_policy *`; i2c/spi `.remove` stays `int` |
| `DRM_UNLOCKED` removed from `enum drm_ioctl_flags` | 17 | replaced with `0`; `DRM_AUTH` / `DRM_RENDER_ALLOW` still exist in v6.12 |
| `__assign_str(dst, src)` -> `__assign_str(dst)` | 21 + 37 macro-arity errors | verified against v6.12 `stage5_get_offsets.h` / `stage6_event_callback.h`; source is captured by `__string(item, src)` |
| `<asm/unaligned.h>` moved, `<tee_drv.h>` at `<linux/tee_drv.h>`, local headers included with `<>` | 12 | header rewrites |
| `pm_runtime_get_if_active(dev, true)` -> 1 arg | 3 | verified against 6.12 signature |
| `no_llseek` -> `noop_llseek`, `spi_master_get_devdata`, `SLAB_MEM_SPREAD`, `GPIOF_DIR_IN` | 8 | token renames |

All transforms are idempotent. Verified with local unit checks before commit.
The script writes `ci-evidence-bsp/donor-fix-report.json`.

## How to apply on the existing VPS workspace

Do **not** re-run `ci/bsp_ci.py patch`: its exact anchors were already consumed
by the earlier `patch` run. Pull the new commit, then:

```bash
cd ~/klee-ack612-kernel
git pull --ff-only
export GITHUB_ACTIONS=true GITHUB_REPOSITORY=KazeTheLight/klee-ack612-kernel \
  RUNNER_TEMP=$HOME/klee-runner-tmp KERNEL_ROOT=$HOME/klee-runner-tmp/ack612-bsp \
  GITHUB_SHA=$(git rev-parse HEAD) GITHUB_RUN_ID=vps-manual GITHUB_RUN_ATTEMPT=1 BSP_MODE=build

python3 tools/fix_ack612_donor.py --root "$KERNEL_ROOT" --dry-run
python3 tools/fix_ack612_donor.py --root "$KERNEL_ROOT"
python3 ci/bsp_ci.py build
echo "EXIT:$?"
```

`tools/build-ack612-bsp-on-vps.sh` now calls the fix script after `patch` for
fresh builds and publishes `ci-evidence-bsp` to
`https://ferrari.serverhive.in/kazethelight/` after every run, success or
failure.

## Residual: needs per-file source inspection (not auto-fixed)

These are semantic API changes; a blind regex would be unsafe. Handle them
after the next build reports which ones are actually reached:

- `drivers/tty/serial/8250/8250_mtk.c:1948` and
  `drivers/dma/mediatek/mtk-uart-apdma.c:779-781`: `struct uart_state.xmit`
  removed; migrate the debug copy to `tty_port.xmit_fifo` / kfifo.
  `uart_circ_clear` / `CIRC_CNT_TO_END` / `struct circ_buf` are gone.
- `drivers/pinctrl/mediatek/pinctrl-paris.c:888,901,1554,1567`: helper now
  takes one more argument.
- `drivers/dma-buf/heaps/mtk_system_heap.c:1473`: shift count >= width, and
  `dma_set_max_seg_size` now returns `void` (assignment to int).
- `drivers/regulator/mt6363-regulator.c`, `mt6368-regulator.c`,
  `mtk-dvfsrc-regulator.c`: ~47 initializers where a name macro now expands
  to int instead of `const char *`, plus non-constant initializers.
- `drivers/power/supply/mtk_charger.c`: `power_supply_desc.num_usb_types`
  replaced by `usb_types` bitmap; enum-to-u32 assignments.
- `drivers/thermal/mediatek/soc_temp_lvts.c`: `thermal_trip` -> `thermal_trip_desc`.
- `drivers/pwm/pwm-mtk-disp.c`: `pwm_ops.owner` removed, `chip.dev` is now a
  value not a pointer, `pwm_apply_state` needs its new signature.
- `drivers/misc/mediatek/rps/rps_perf.c`: private `struct rps_map`,
  `RPS_MAP_SIZE`, `rps_needed` come from a header not included by the donor.
- `drivers/misc/mediatek/geniezone/gz_ffa.c`: `ffa_linux_errmap` /
  `ffa_to_linux_errno` are now upstream; drop the local definitions.
- `drivers/misc/mediatek/nfc/p73-spi/p73.c`, `.../ese/ese_driver.c`:
  `spi_device.master` -> `.controller` (3 sites).
- `sound/soc/mediatek/common/mtk-afe-fe-dai.c`: `snd_printk` removed; use
  `pr_err` / `dev_err`.
- `drivers/misc/mediatek/apusys/power/2.5/inc/apu_common.h` and
  `drivers/power/supply/mtk_charger_algorithm_class.h`: `const` on return
  type has no effect (warning as error).
- `drivers/mmc/host/cqhci-core.c:482`: `cqhci_set_tran_desc` static/non-static
  mismatch.
- `drivers/usb/mtu3/mtu3_core.c`: `enum usb_device_speed` vs `enum mtu3_speed`.

The scheduler vendor modules remain deferred and no DTB/DTBO/vbmeta or device
operation is involved in any step above.
