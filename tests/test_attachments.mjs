import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("../webui/board-store.js", import.meta.url), "utf8")
  .replace(/^import [\s\S]*?;\n/gm, "")
  .replace(/^export /gm, "");

function loadBoard(fetchApi, toastFrontendError = () => {}) {
  return vm.runInNewContext(`${source}\nstore`, {
    createStore: (_name, state) => state,
    chatAttachments: { getServerFileUrl: name => `/a0/usr/uploads/${encodeURIComponent(name)}` },
    fetchApi,
    FormData,
    toastFrontendError,
  });
}

test("card uploads work without the chat store's attachment limit method", async () => {
  const filenames = ["screen 100%.png", "photo.jpeg"];
  const board = loadBoard(async (url, options) => {
    if (url === "/get_work_dir_files?limits=1") {
      return Response.json({ limits: { max_file_bytes: 32 } });
    }
    assert.equal(url, "/upload");
    assert.equal(options.method, "POST");
    assert.deepEqual(options.body.getAll("file").map(file => file.name), filenames);
    return Response.json({ filenames });
  });
  board.pendingAttachments = filenames.map(name => ({ file: new File(["image"], name), name }));

  assert.deepEqual(Array.from(await board.saveAttachments()), filenames.map(name => `/a0/usr/uploads/${name}`));
  assert.equal(board.pendingAttachments.length, 0);
});

test("selected container files merge without uploading or replacing existing paths", async () => {
  const errors = [];
  const board = loadBoard(() => assert.fail("Existing files should not be uploaded"), message => errors.push(message));
  board.draft.attachments = ["/a0/existing.png", ""];

  assert.equal(board.addAttachmentPaths(["/a0/existing.png", "/a0/new image.jpeg"]), true);
  assert.deepEqual(Array.from(await board.saveAttachments()), ["/a0/existing.png", "/a0/new image.jpeg"]);
  assert.equal(board.addAttachmentPaths(Array.from({ length: 19 }, (_, i) => `/a0/file-${i}`)), false);
  assert.match(errors[0], /up to 20 attachments/);
  assert.equal(board.draft.attachments.length, 2);
});

test("the server's file limit rejects oversized attachments before upload", async () => {
  const board = loadBoard(async url => {
    assert.equal(url, "/get_work_dir_files?limits=1");
    return Response.json({ limits: { max_file_bytes: 4 } });
  });
  const file = new File(["image"], "screen.png");
  board.pendingAttachments = [{ file, name: file.name }];

  await assert.rejects(board.saveAttachments(), /screen\.png exceeds the attachment size limit/);
  assert.equal(board.pendingAttachments.length, 1);
});
