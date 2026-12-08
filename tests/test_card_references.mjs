import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../webui/card-references.js", import.meta.url), "utf8")
  .replace(/^import .*;\n/gm, "");

test("card references use the board's workspace and preserve field-specific formats", async () => {
  const document = { activeElement: null };
  const scopes = [];
  const picker = vm.runInNewContext(source, {
    createStore: (_name, state) => state,
    document,
    window: { innerHeight: 600 },
    Event,
    fetchApi: async url => {
      assert.equal(new URL(url, "http://localhost").searchParams.get("path"), "/a0/usr/projects/demo/Images/");
      return Response.json({ data: { entries: [{ path: "a0/usr/projects/demo/Images/ship photo.png" }] } });
    },
    callJsonApi: async (_url, input) => {
      scopes.push(input.project_name);
      return { skills: [] };
    },
  });
  const board = { project: "demo", draft: {}, options: { workdir: "/a0/usr/projects/demo", profiles: [] } };
  const menu = { style: {}, showPopover() {}, hidePopover() {} };
  for (const [mode, initial, expected] of [
    ["text", "Read @./Images/ship", "Read @[./Images/ship photo.png] "],
    ["attachments", "/a0/existing.png\n@./Images/ship", "/a0/existing.png\n/a0/usr/projects/demo/Images/ship photo.png"],
  ]) {
    const field = {
      dataset: { references: mode }, maxLength: -1, value: initial,
      selectionStart: initial.length, selectionEnd: initial.length,
      getBoundingClientRect: () => ({ left: 20, top: 20, bottom: 40, width: 300 }),
      setAttribute() {}, removeAttribute() {}, dispatchEvent() {},
      setRangeText(value, start, end) { this.value = this.value.slice(0, start) + value + this.value.slice(end); },
    };
    document.activeElement = field;
    await picker.update(field, menu, board);
    assert.equal(picker.items.length, 1);
    picker.apply(picker.items[0]);
    assert.equal(field.value, expected);
  }
  assert.deepEqual(scopes, ["demo"]);
});
