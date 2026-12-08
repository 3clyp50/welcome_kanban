import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../webui/board-store.js", import.meta.url), "utf8")
  .replace(/^import [\s\S]*?;\n/gm, "")
  .replace(/^export /gm, "");
const loadBoard = globals => vm.runInNewContext(`${source}\nstore`, { createStore: (_name, state) => state, ...globals });

test("a whole destination list accepts a drop in either direction", () => {
  const lanes = ["todo", "done"].map((id, index) => ({
    dataset: { lane: id },
    getBoundingClientRect: () => ({ left: index * 110, width: 100 }),
    closest() { return this; },
  }));
  const add = { closest: () => null };
  const row = { contains: hit => hit !== null, querySelectorAll: () => lanes };
  const document = { elementFromPoint: (x, y) => y < 0 ? null : x < 100 ? lanes[0] : x < 210 ? lanes[1] : add };
  const board = loadBoard({ document });
  board.lists = [{ id: "todo" }, { id: "done" }];

  board.dragListId = "todo";
  assert.deepEqual({ ...board.listDropTarget(row, 115, 50) }, { id: "done", before: false, position: 1 });
  assert.deepEqual({ ...board.listDropTarget(row, 225, 50) }, { id: "done", before: false, position: 1 });
  assert.equal(board.listDropTarget(row, 50, 50), null);
  assert.equal(board.listDropTarget(row, 115, -10), null);

  board.dragListId = "done";
  assert.deepEqual({ ...board.listDropTarget(row, 95, 50) }, { id: "todo", before: true, position: 0 });
});

test("a captured drag follows layout changes and cancellation cleans up the gesture", () => {
  const calls = [];
  let frame;
  const board = loadBoard({
    document: { elementFromPoint: () => null },
    requestAnimationFrame: callback => { frame = callback; return 1; },
    cancelAnimationFrame: () => { frame = null; },
  });
  let captured;
  const grip = {
    setPointerCapture: id => { captured = id; },
    hasPointerCapture: id => captured === id,
    releasePointerCapture: () => { captured = null; },
  };
  const row = { getBoundingClientRect: () => ({ left: 0, right: 400, top: 0, bottom: 100 }) };
  let hit = null;
  board.lists = [{ id: "todo" }, { id: "done" }];
  board.setListTooltips = (_row, enabled) => calls.push(enabled);
  board.listDropTarget = () => hit;
  board.startListPointer({
    button: 0, isPrimary: true, pointerId: 4, clientX: 200, clientY: 50,
    currentTarget: grip, preventDefault() {},
  }, board.lists[0], row);
  assert.equal(captured, 4);
  board.moveListPointer({ pointerId: 4, clientX: 210, clientY: 50 });
  assert.equal(board.dragListId, "todo");
  assert.equal(board.listDrop, null);
  hit = { id: "done", position: 1 };
  frame();
  assert.equal(board.listDrop, hit);

  board.endListPointer({ pointerId: 2 });
  assert.equal(captured, 4);
  board.endListPointer({ pointerId: 4 });
  assert.equal(captured, null);
  assert.equal(frame, null);
  assert.equal(board.dragListId, null);
  assert.equal(board.listDrop, null);
  board.resumeListTooltips({ clientX: 210, clientY: 50 });
  assert.deepEqual(calls, [false]);
  board.resumeListTooltips({ clientX: 220, clientY: 50 });
  assert.deepEqual(calls, [false, true]);
  assert.equal(board.listTooltipPoint, null);
});

test("an inline list rename saves a changed name once", async () => {
  const requests = [];
  const board = loadBoard({});
  board.request = async data => {
    requests.push(data);
    return { lists: [{ id: "todo", label: data.list.label, statuses: ["todo"] }] };
  };
  const lane = { id: "todo", label: "To do" };

  board.renaming = "todo";
  await board.renameList(lane, "  To do ");
  board.renaming = "todo";
  await board.renameList(lane, "Next");
  await board.renameList(lane, "Again");

  assert.deepEqual(requests.map(data => ({ ...data.list })), [{ id: "todo", label: "Next" }]);
  assert.equal(board.lists[0].label, "Next");
  assert.equal(board.renaming, null);
});
