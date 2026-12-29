import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../ui_shoot.py", import.meta.url), "utf8");
const predicate = source.match(/LOADING_GONE = r"""([\s\S]*?)"""/)?.[1];
assert.ok(predicate, "the screenshot readiness predicate must exist");

function isReady(textValue) {
  const parent = {
    parentElement: null,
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

assert.equal(isReady("Loading folders…"), false, "a visible loading message must block capture");
assert.equal(isReady("Loading updates…"), false, "a loading status with an unlisted subject must block capture");
assert.equal(isReady("Loading… 42%"), false, "loading progress text must block capture");
assert.equal(
  isReady("Loading your workspace while we check repository permissions, project settings, saved preferences, branch metadata, and current session state before opening the dashboard"),
  false,
  "long loading copy without an ellipsis must block capture",
);
assert.equal(isReady("Lade Daten…"), false, "an unrecognized language loading message must block capture");
assert.equal(isReady("正在加载文件…"), false, "loading status without a listed language root must block capture");
assert.equal(
  isReady("Loading your workspace while we check repository permissions, project settings, saved preferences, branch metadata, and current session state before opening the dashboard…"),
  false,
  "long visible loading copy must block capture",
);
assert.equal(
  isReady("Loading files into a project starts with choosing a folder."),
  true,
  "ordinary explanatory copy must not block capture",
);
assert.equal(isReady("Loading complete"), true, "static completion copy must not block capture");
assert.equal(isReady("Loading complete…"), true, "completion copy with an ellipsis must not block capture");
assert.equal(isReady("Loading files"), true, "a static heading must not block capture");
assert.equal(
  isReady("Choose a folder, then wait…"),
  true,
  "ordinary explanatory copy ending in an ellipsis must not block capture",
);
assert.equal(isReady("More options…"), true, "a static ellipsis button must not block capture");
assert.deepEqual(
  [
    isReady("Loading files into a project starts with choosing a folder"),
    isReady("Loading your workspace. Please wait…"),
  ],
  [true, false],
  "static copy must not block capture, and a punctuated loading status must",
);
console.log("Issue #694 loading copy predicate: PASS");
