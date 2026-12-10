"""Browser-independent checks for slide export and the bundled PPTX writer."""

import base64
import io
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET
import zipfile


STATIC = Path(__file__).resolve().parents[1] / "web_static"
NODE = shutil.which("node")
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}


@unittest.skipUnless(NODE, "Node.js is required to exercise the deck exporter")
class DeckExportTests(unittest.TestCase):
    def run_js(self, body):
        result = subprocess.run(
            [NODE, "-"],
            input=f"""const assert = require("node:assert/strict");
const exportPath = {json.dumps(str(STATIC / "deck_export.js"))};
const vendorPath = {json.dumps(str(STATIC / "vendor" / "pptxgen.bundle.js"))};
const {{inch, pt, color, listLevel, listNumber, chartOptions, tableSpans, tableWidths, writePptx}} = require(exportPath);
{body}
""",
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_units_and_color(self):
        self.run_js("""
assert.equal(inch(1920), 40 / 3);
assert.equal(inch(1440) / inch(1080), 4 / 3);
assert.equal(pt(32), 16);
assert.deepEqual(color("#0f8"), {color: "00FF88", transparency: 0});
assert.deepEqual(color("#11223300"), {color: "112233", transparency: 100});
assert.deepEqual(color("rgb(100% 0% 50% / 50%)", 0.5), {color: "FF0080", transparency: 75});
assert.deepEqual(color("rgba(10, 20, 30, 0.25)"), {color: "0A141E", transparency: 75});
assert.deepEqual(color("transparent"), {color: "000000", transparency: 100});
""")

    def test_list_levels_and_numbering(self):
        self.run_js("""
const el = (localName, parentElement) => ({localName, parentElement});
const root = el("li", el("ul"));
const nested = el("li", el("ol", root));
assert.equal(listLevel(root), 0);
assert.equal(listLevel(nested), 1);
assert.equal(listLevel(el("li", el("ul", nested))), 2);
assert.equal(listNumber([null, null], 6, 1, 1), 7);
assert.equal(listNumber([null, 10, null], 6, 1, 2), 11);
assert.equal(listNumber([null, null, null], 2, -1, 2), 0);
""")

    def test_native_chart_mapping(self):
        self.run_js(r'''
const data = {labels: ["A", "B"], series: [{name: "x", values: [-2, 4]}, {name: "y", values: [2, 6]}],
  colors: ["#aef"], unit: " kg", max: 10, legend: false};
for (const [type, native, direction, grouping] of [
  ["bar", "bar", "col", "clustered"], ["hbar", "bar", "bar", "clustered"],
  ["stacked", "bar", "col", "stacked"], ["line", "line", "col", "clustered"],
  ["area", "area", "col", "clustered"], ["pie", "pie", "col", "clustered"],
  ["doughnut", "doughnut", "col", "clustered"],
]) {
  const {type: result, series, options} = chartOptions({...data, type}, {}, "Accessible chart");
  assert.deepEqual([result, options.barDir, options.barGrouping], [native, direction, grouping]);
  assert.deepEqual(options.chartColors, ["AAEEFF", "2F6B5B"]);
  assert.equal(options.showLegend, false);
  assert.equal(options.altText, "Accessible chart");
  assert.equal(options.valAxisLabelFormatCode, '0.##" kg"');
  const round = type === "pie" || type === "doughnut";
  assert.equal(options.valAxisMaxVal, round ? undefined : 10);
  assert.equal(series.length, round ? 1 : 2);
  assert.deepEqual(series[0].values, round ? [0, 4] : [-2, 4]);
}
''')

    def test_table_grid_with_spans(self):
        self.run_js("""
const cell = (colspan = 1, rowspan = 1) => ({colspan, rowspan});
const spans = tableSpans([[cell(2, 2), cell()], [cell()], [cell(), cell(2)]]);
assert.deepEqual(spans.map(row => row.map(c => c.col)), [[0, 2], [2], [0, 1]]);
const bounds = [[[2, 68], [72, 98]], [[72, 98]], [[2, 28], [32, 98]]];
const measured = spans.map((row, i) => row.map((span, j) => {
  const [left, right] = bounds[i][j];
  return {...span, left, right};
}));
assert.deepEqual(tableWidths(measured, 100), [30, 40, 30]);
assert.deepEqual(tableWidths([[{col: 0, colspan: 3, left: 0, right: 12}]], 12), [4, 4, 4]);
""")

    def test_pptx_zip_contains_table_geometry_charts_and_notes(self):
        encoded = self.run_js("""
const fs = require("node:fs");
const vm = require("node:vm");
const sandbox = {setTimeout, clearTimeout, console};
sandbox.window = sandbox;
vm.createContext(sandbox, {codeGeneration: {strings: false, wasm: false}});
vm.runInContext(fs.readFileSync(vendorPath, "utf8"), sandbox);
globalThis.JSZip = sandbox.JSZip;
const file = vm.runInContext("new PptxGenJS()", sandbox);
file.defineLayout({name: "SHAFT", width: inch(1440), height: inch(1080)});
file.layout = "SHAFT";
const slide = file.addSlide();
slide.addTable([
  [{text: [{text: "Red", options: {bold: true}}, {text: " and blue", options: {italic: true}}],
    options: {colspan: 2, rowspan: 2, fill: {color: "FFDDCC"}, valign: "middle",
      margin: [0.1, 0.2, 0.3, 0.4]}}],
  [{text: "Third column"}],
  ["A", "B", "C"],
], {x: 1, y: 1, w: 4, h: 2, colW: [1, 2, 1], rowH: [0.5, 0.5, 1], autoPage: false});
for (const type of ["bar", "hbar", "stacked", "line", "area", "pie", "doughnut"]) {
  const chart = chartOptions({type, labels: ["A", "B"], series: [{name: "S", values: [1, 2]}],
    unit: " kg", max: 8}, {x: 5, y: 1, w: 3, h: 2}, "Native " + type);
  slide.addChart(chart.type, chart.series, chart.options);
}
file.addSlide();
slide.addText([{text: "first", options: {}}, {text: "second", options: {softBreakBefore: true}}],
  {x: 1, y: 4, w: 4, h: 1, indentLevel: 2, bullet: {type: "number", numberStartAt: 12, indent: 24}});
slide.addText([{text: "Go to next", options: {hyperlink: {slide: 2}}}], {x: 1, y: 5});
slide.addNotes("Speaker notes");
writePptx(file).then(data => process.stdout.write(data), error => {
  console.error(error);
  process.exitCode = 1;
});
""")
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as archive:
            root = ET.fromstring(archive.read("ppt/slides/slide1.xml"))
            size = ET.fromstring(archive.read("ppt/presentation.xml")).find("p:sldSz", NS)
            self.assertEqual((int(size.get("cx")), int(size.get("cy"))), (9144000, 6858000))
            widths = [int(col.get("w")) for col in root.findall(".//a:gridCol", NS)]
            self.assertEqual(widths, [914400, 1828800, 914400])
            self.assertEqual(sum(widths), 4 * 914400)
            table_rows = root.findall(".//a:tr", NS)
            cells = table_rows[0].findall("a:tc", NS)
            self.assertEqual(cells[0].attrib, {"rowSpan": "2", "gridSpan": "2"})
            self.assertEqual(cells[1].get("hMerge"), "1")
            self.assertEqual(table_rows[1].find("a:tc", NS).get("vMerge"), "1")
            properties = cells[0].find("a:tcPr", NS)
            self.assertEqual(properties.get("anchor"), "ctr")
            self.assertEqual(properties.get("marL"), "365760")
            self.assertNotIn("mid", [el.get("anchor") for el in root.iter()])
            self.assertTrue(all(len(p.findall("a:pPr", NS)) <= 1 for p in root.findall(".//a:p", NS)))
            self.assertIsNotNone(root.find(".//a:pPr[@lvl='2'][@marL='304800']/a:buAutoNum[@startAt='12']", NS))
            self.assertIsNotNone(root.find(".//a:br", NS))
            self.assertIsNotNone(root.find(".//a:hlinkClick[@action='ppaction://hlinksldjump']", NS))
            self.assertIn(b"Speaker notes", archive.read("ppt/notesSlides/notesSlide1.xml"))
            for i, kind in enumerate(("bar", "bar", "bar", "line", "area", "pie", "doughnut"), 1):
                chart = ET.fromstring(archive.read(f"ppt/charts/chart{i}.xml"))
                self.assertIsNotNone(chart.find(f".//c:{kind}Chart", NS))
                if i < 6:
                    fmt = chart.find(".//c:valAx/c:numFmt", NS)
                    self.assertEqual(fmt.get("formatCode"), '0.##" kg"')
                    self.assertIsNotNone(chart.find(".//c:valAx/c:scaling/c:max[@val='8']", NS))
                    grid = chart.find(".//c:valAx/c:majorGridlines/c:spPr/a:ln", NS)
                    self.assertEqual(grid.get("w"), "6350")
                    self.assertIsNotNone(grid.find("a:solidFill/a:srgbClr[@val='DAE0E8']", NS))
                    for axis in ("catAx", "valAx"):
                        self.assertIsNotNone(chart.find(f".//c:{axis}/c:spPr/a:ln/a:solidFill/a:srgbClr[@val='DAE0E8']", NS))
                if i == 2:
                    self.assertIsNotNone(chart.find(".//c:catAx/c:scaling/c:orientation[@val='maxMin']", NS))
                    self.assertEqual([label.text for label in chart.findall(".//c:cat//c:pt/c:v", NS)], ["A", "B"])
                if kind == "line":
                    marker = chart.find(".//c:lineChart/c:ser/c:marker", NS)
                    self.assertIsNotNone(marker.find("c:symbol[@val='circle']", NS))
                    self.assertIsNotNone(marker.find("c:size[@val='5']", NS))
                if kind == "area":
                    series = chart.find(".//c:areaChart/c:ser/c:spPr", NS)
                    self.assertIsNotNone(series.find("a:solidFill/a:srgbClr[@val='2457C5']/a:alpha[@val='20000']", NS))
                    self.assertIsNotNone(series.find("a:ln[@w='25400']/a:solidFill/a:srgbClr[@val='2457C5']", NS))
                if kind in ("pie", "doughnut"):
                    self.assertIsNotNone(chart.find(".//c:legend/c:legendPos[@val='r']", NS))
            self.assertIsNotNone(root.find(".//p:cNvPr[@descr='Native doughnut']", NS))
            ids = [node.get("id") for node in root.findall(".//p:cNvPr", NS)]
            self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
