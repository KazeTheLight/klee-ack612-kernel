"""Regression tests for tools/fix_ack612_donor.py.

The donor-fix transforms are order-sensitive: GLOBAL_* rules run before
SEMANTIC_FIXES, so per-file literals must match the POST-global text.
These tests lock that contract, idempotence (double-apply is a VPS resume
path), and the absence of duplicate SEMANTIC_FIXES keys (which silently
shadow earlier entries in a dict literal).
"""
import ast
import importlib.util
import re
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "fix_ack612_donor.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("fix_ack612_donor", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_pipeline(mod, text, rel):
    """Mirror process_file()'s transform order exactly."""
    headers = set()
    for pattern, header in mod.GLOBAL_INCLUDE_RULES:
        if re.search(pattern, text):
            headers.add(header)
    for old, new in mod.GLOBAL_RENAMES.items():
        text = text.replace(old, new)
    for pattern, repl in mod.GLOBAL_REGEX_RENAMES:
        text, _ = re.subn(pattern, repl, text)
    text, _ = mod.ensure_includes(text, sorted(headers))
    text, _ = mod.rewrite_headers(text)
    text, _ = mod.fix_assign_str(text)
    text, _ = mod.fix_drm_unlocked(text)
    text, _ = mod.fix_pm_runtime(text)
    text, _ = mod.fix_remove_callbacks(text)
    text, _ = mod.fix_semantics(text, rel)
    for old, new in mod.TOKEN_RENAMES.get(rel, {}).items():
        text = text.replace(old, new)
    return text


class SemanticDictHygieneTest(unittest.TestCase):
    def test_no_duplicate_semantic_keys(self):
        tree = ast.parse(TOOL.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SEMANTIC_FIXES"
                for t in node.targets
            ):
                keys = [
                    k.value
                    for k in node.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                ]
                self.assertEqual(
                    len(keys), len(set(keys)),
                    f"duplicate SEMANTIC_FIXES keys shadow entries: "
                    f"{sorted({k for k in keys if keys.count(k) > 1})}",
                )
                return
        self.fail("SEMANTIC_FIXES not found")


class PipelineOrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_tool()

    def test_iommu_sync_map_returns_int_with_value(self):
        # Pristine donor: `static void ... { ... return; }`. One pipeline
        # pass (== one VPS build) must yield `static int` + `return 0;`
        # with no bare `return;` left (run 040930 regression).
        src = (
            "static void mtk_iommu_sync_map(struct iommu_domain *domain,\n"
            "\t\t\t       unsigned long iova, size_t size)\n"
            "{\n"
            "\tif (iova > (iova + size)) {\n"
            "\t\treturn;\n"
            "\t}\n"
            "}\n"
        )
        out = run_pipeline(self.mod, src, "drivers/iommu/mtk_iommu.c")
        self.assertIn("static int mtk_iommu_sync_map(", out)
        self.assertNotIn("return;", out.replace("return 0;", ""))
        self.assertIn("return 0;", out)

    def test_apdma_xmit_block_neutralised_without_dangling_refs(self):
        src = (
            "\t\tstruct uart_8250_port *p = (struct uart_8250_port *)d->vd.tx.callback_param;\n"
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
            "\t\t}\n"
        )
        out = run_pipeline(self.mod, src, "drivers/dma/mediatek/mtk-uart-apdma.c")
        self.assertNotIn("u_state->xmit", out)
        self.assertNotIn("CIRC_CNT_TO_END", out)
        self.assertNotIn("ptr", out)
        self.assertNotIn("dump_len", out)

    def test_lvts_set_trip_temp_signature_after_globals(self):
        # Pristine uses tz->devdata; the global thermal accessor regex runs
        # first, so the semantic literal must match the post-global cast.
        src = (
            "static int soc_temp_lvts_set_trip_temp(struct thermal_zone_device *tz,\n"
            "\t\tint trip, int temp)\n"
            "{\n"
            "\tstruct soc_temp_tz *lvts_tz = (struct soc_temp_tz *)tz->devdata;\n"
            "\tstruct lvts_data *lvts_data = lvts_tz->lvts_data;\n"
            "\tconst struct thermal_trip *trip_points;\n"
            "\n"
            "\tint ret;\n"
            "\n"
            "\ttrip_points = lvts_data->tz_dev->trips;\n"
            "\tif (!trip_points)\n"
            "\t\treturn -EINVAL;\n"
            "\n"
            "\tif (trip_points[trip].type != THERMAL_TRIP_CRITICAL || lvts_tz->id != 0)\n"
            "\t\treturn 0;\n"
            "}\n"
        )
        out = run_pipeline(self.mod, src, "drivers/thermal/mediatek/soc_temp_lvts.c")
        self.assertIn("const struct thermal_trip *trip, int temp", out)
        self.assertIn("trip->type != THERMAL_TRIP_CRITICAL", out)
        self.assertNotIn("tz_dev->trips", out)
        self.assertNotIn("trip_points[trip]", out)

    def test_p73_chip_select_literal_matches_post_global_text(self):
        # GLOBAL_RENAMES rewrites spi->master -> spi->controller first; the
        # semantic literal must use the post-global form or it never fires.
        src = (
            'pr_info("%s chip select : %d , bus number = %d \\n", __FUNCTION__, '
            'spi->chip_select, spi->master->bus_num);\n'
        )
        out = run_pipeline(
            self.mod, src, "drivers/misc/mediatek/nfc/p73-spi/p73.c")
        self.assertNotIn("chip_select", out)
        self.assertIn("spi->controller->bus_num", out)

    def test_thermal_trace_lock_stub_applied_exactly_once(self):
        src = (
            "#define CREATE_TRACE_POINTS\n"
            "#include \"thermal_trace.h\"\n"
            "read_lock(&dev_base_lock);\n"
        )
        rel = "drivers/thermal/mediatek/thermal_trace.c"
        once = run_pipeline(self.mod, src, rel)
        twice = run_pipeline(self.mod, once, rel)
        self.assertEqual(once.count("DEFINE_RWLOCK(dev_base_lock)"), 1)
        self.assertEqual(once, twice)

    def test_mml_prop_kept_p_dropped(self):
        # prop is still used by of_property_for_each_string; only p orphans.
        src = (
            "\tstruct property *prop;\n"
            "\tconst __be32 *p;\n"
            "\tof_property_for_each_u32(node, \"x\", prop, p, value) {\n"
            "\tof_property_for_each_string(node, \"y\", prop, name) {\n"
        )
        out = run_pipeline(
            self.mod, src, "drivers/gpu/drm/mediatek/mml/mtk-mml-sys.c")
        self.assertIn("struct property *prop;", out)
        self.assertNotIn("const __be32 *p;", out)

    def test_trace_include_path_rewritten(self):
        src = "#define TRACE_INCLUDE_PATH .\n"
        out = run_pipeline(
            self.mod, src, "drivers/interconnect/mediatek/mmqos_events.h")
        self.assertIn(
            "#define TRACE_INCLUDE_PATH "
            "kernel_device_modules-6.6/drivers/interconnect/mediatek", out)

    def test_pipeline_is_idempotent_on_mixed_fixture(self):
        src = (
            "#define CREATE_TRACE_POINTS\n"
            "#include \"thermal_trace.h\"\n"
            "static int foo_remove(struct platform_device *pdev)\n"
            "{\n\treturn 0;\n}\n"
            "static struct platform_driver foo_drv = { .remove = foo_remove };\n"
        )
        rel = "drivers/thermal/mediatek/thermal_trace.c"
        once = run_pipeline(self.mod, src, rel)
        twice = run_pipeline(self.mod, once, rel)
        self.assertEqual(once, twice)
        self.assertIn("static void foo_remove(", once)


if __name__ == "__main__":
    unittest.main()
