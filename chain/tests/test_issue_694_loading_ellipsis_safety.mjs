import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../ui_shoot.py", import.meta.url), "utf8");
const predicate = source.match(/LOADING_GONE = r"""([\s\S]*?)"""/)?.[1];
assert.ok(predicate, "the screenshot readiness predicate must exist");

function isReady(textValue, tagName = "DIV") {
  const parent = {
    tagName,
    parentElement: null,
    getAttribute: () => null,
    getBoundingClientRect: () => ({ width: 10, height: 10, right: 10, bottom: 10, left: 0, top: 0 }),
  };
  const textNode = { nodeValue: textValue, parentElement: parent };
  let visited = false;
  const context = {
    NodeFilter: { SHOW_TEXT: 4 },
    innerWidth: 1440,
    innerHeight: 900,
    getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1" }),
    document: {
      body: {},
      createTreeWalker: () => ({
        currentNode: null,
        nextNode() {
          if (visited) return false;
          visited = true;
          this.currentNode = textNode;
          return true;
        },
      }),
      querySelectorAll: () => [],
    },
  };
  return vm.runInNewContext(`(${predicate})()`, context);
}

assert.equal(isReady("Getting started…", "H1"), true, "static heading copy must not block capture");
assert.equal(isReady("Welcome aboard…"), true, "ordinary body copy ending in an ellipsis must not block capture");
assert.equal(isReady("Loading folders"), false, "a known text-only loading status must block capture without punctuation");
assert.equal(isReady("More options…", "BUTTON"), true, "static control copy must not block capture");
assert.equal(isReady("Choose a folder, then wait…", "P"), true, "explanatory copy must not block capture");
assert.equal(isReady("Loading folders…"), false, "a recognized loading status must block capture");
assert.equal(isReady("Lade Daten…"), false, "an unlisted localized loading status must block capture");
assert.equal(isReady("正在加载文件…"), false, "a CJK loading status must block capture");
console.log("Issue #694 ellipsis context checks: PASS");
