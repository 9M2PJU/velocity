// The Slate panel tabs live inside a `.ptabs` box, which console.css also
// styles for the phone tab bar (`.ptabs button`: a column, padded icon). The
// Slate rule must pin its own row, or the Ops count badge wraps under the label.
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const slate = readFileSync(path.join(here, "slate.css"), "utf8");
const consoleCss = readFileSync(path.join(here, "../shell/console.css"), "utf8");

const block = (css: string, selector: string): string => {
  const i = css.indexOf(`${selector} {`);
  return i < 0 ? "" : css.slice(i, css.indexOf("}", i));
};

describe("Slate panel tabs", () => {
  it("still share the .ptabs class the phone tab bar styles as a column", () => {
    // If this ever stops being true the pin below is dead weight, not a bug.
    expect(block(consoleCss, ".ptabs button")).toContain("flex-direction: column");
  });

  it("pin a row and an unpadded icon on Slate's own rule", () => {
    expect(block(slate, ".slate-shell .sl-ptabs .t")).toContain(
      "flex-direction: row",
    );
    expect(block(slate, ".slate-shell .sl-ptabs .t > svg")).toContain(
      "padding: 0",
    );
  });
});
