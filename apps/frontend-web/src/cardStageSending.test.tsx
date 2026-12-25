// @vitest-environment node
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { JSDOM } from "jsdom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CardSchema } from "./api";
import { CardStageActions } from "./CardParts";

// #713: while a press is unanswered, the card's stage buttons say so and take no second one.
const card = CardSchema.parse({
  card_key: "FCT-42",
  tenant_id: "default",
  title: "x",
  acceptance_criteria: [],
  status: "backlog",
  priority: 1,
  tier: "low",
  assignee: null,
  milestone: null,
  correlation_key: null,
  repository_id: null,
  created_at: "2026-01-01",
  updated_at: "2026-01-01",
  stage_runs: {},
});

let dom: JSDOM;
let root: Root;

beforeEach(() => {
  dom = new JSDOM("<!doctype html><div id='root'></div>");
  vi.stubGlobal("window", dom.window);
  vi.stubGlobal("document", dom.window.document);
  vi.stubGlobal("navigator", dom.window.navigator);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  root = createRoot(dom.window.document.getElementById("root") as HTMLElement);
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  vi.unstubAllGlobals();
});

const button = (name: string) =>
  dom.window.document.querySelector(`button[aria-label="${name} FCT-42"]`) as HTMLButtonElement;

describe("a stage press that is not answered yet", () => {
  it("disables the stage buttons until the answer arrives", async () => {
    let answer = () => {};
    const onStage = vi.fn(() => new Promise<void>((resolve) => (answer = resolve)));
    act(() => {
      root.render(<CardStageActions card={card} busy={false} onStage={onStage} />);
    });

    act(() => {
      button("Plan").click();
    });
    act(() => {
      button("Plan").click();
    });
    act(() => {
      button("Code").click();
    });

    expect(onStage).toHaveBeenCalledTimes(1);
    expect(button("Plan").textContent).toBe("Plan…");
    expect(button("Plan").getAttribute("aria-busy")).toBe("true");

    await act(async () => {
      answer();
      await Promise.resolve();
    });
    expect(button("Plan").textContent).toBe("Plan");
    expect(button("Plan").disabled).toBe(false);
  });
});
