import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AskResponse, GeoSpec } from "./ask";
import { PlanStrip } from "./PlanStrip";

function place(name: string, geoid: string, forSpec: string, inSpec: string): GeoSpec {
  return {
    level: "place",
    name,
    geoid,
    for_spec: forSpec,
    in_spec: inSpec,
    dataset: "acs5",
    vintage: 2024,
    codes: {},
  };
}

const springfieldMo = place(
  "Springfield city, Missouri",
  "1600000US2970000",
  "place:70000",
  "state:29",
);
const springfieldIl = place(
  "Springfield city, Illinois",
  "1600000US1772000",
  "place:72000",
  "state:17",
);

const result: AskResponse = {
  answer: "Prose that names B99999 in Alaska.",
  urls: ["https://api.census.gov/data/2024/acs/acs5"],
  requested_years: [2017, 2018, 2019, 2020, 2021, 2022, 2023],
  attempted_years: [2017, 2022],
  succeeded_years: [2017, 2022],
  failed_years: [],
  omitted_years: [2018, 2019, 2020, 2021, 2023],
  omission_reasons: [],
  legs: [],
  rows: [],
  moe: [],
  geoid: springfieldMo.geoid,
  universe: "Total population",
  table_id: "B01003",
  alternatives: [
    {
      table_id: "B01001",
      title: "Sex by Age",
      universe: "Total population",
      reason: "age breakdown of the same universe",
    },
  ],
  warnings: [
    { code: "ambiguous_place", detail: "several Springfields", candidates: [springfieldMo, springfieldIl] },
  ],
  comparisons: [],
  plan: {
    table_id: "B01003",
    variables: ["B01003_001E"],
    dataset: "acs5",
    years: [2017, 2022],
    requested_years: [2017, 2018, 2019, 2020, 2021, 2022, 2023],
    geographies: [springfieldMo],
    allow_overlapping_acs5: false,
  },
  chart_unavailable: false,
};

describe("PlanStrip", () => {
  it("renders the returned plan, not answer prose", () => {
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={async () => true} onClearError={() => undefined} />,
    );
    expect(screen.getByRole("heading", { name: "Plan" })).toBeTruthy();
    expect(screen.getByText("acs5")).toBeTruthy();
    expect(screen.getByText(/requested 2017, 2018, 2019, 2020, 2021, 2022, 2023/)).toBeTruthy();
    expect(screen.getByText(/fetched 2017, 2022/)).toBeTruthy();
    expect(screen.getByText(/omitted 2018, 2019, 2020, 2021, 2023/)).toBeTruthy();
    expect(screen.getByText("B01003")).toBeTruthy();
    expect(screen.getByText(/Springfield city, Missouri \(1600000US2970000\)/)).toBeTruthy();
    expect(screen.getByText("not allowed")).toBeTruthy();
    expect(screen.queryByText(/B99999|Alaska/)).toBeNull();
    expect(screen.getByRole("button", { name: "B01001 — Sex by Age — Total population" })).toBeTruthy();
    expect(screen.getByText("Sex by Age")).toBeTruthy();
    expect(screen.getByText("age breakdown of the same universe")).toBeTruthy();
  });

  it("enters edit mode, restores the draft on cancel, and returns focus to the strip", async () => {
    const user = userEvent.setup({ delay: null });
    const onApply = vi.fn(async () => true);
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={onApply} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    expect(document.activeElement).toBe(screen.getByLabelText("Table"));
    await user.clear(screen.getByLabelText("Table"));
    await user.type(screen.getByLabelText("Table"), "NOPE");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Table")).toBeNull();
    expect(screen.getByText("B01003")).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector(".plan-strip")));
  });

  it("preserves all held IDs for a year edit and applies a user-selected subset", async () => {
    const user = userEvent.setup({ delay: null });
    const onApply = vi.fn(async () => false);
    const ids = Array.from({ length: 30 }, (_, i) => `B01001_${String(i + 1).padStart(3, "0")}E`);
    const large = { ...result, plan: { ...result.plan, table_id: "B01001", variables: ids } };
    render(<PlanStrip result={large} busy={false} error="" field="" onApply={onApply} onClearError={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    await user.clear(screen.getByLabelText("Requested years"));
    await user.type(screen.getByLabelText("Requested years"), "2019");
    const apply = screen.getByRole("button", { name: "Apply" });
    await user.click(apply);
    expect(onApply).toHaveBeenLastCalledWith(expect.objectContaining({ variables: ids, years: [2019] }));
    const estimates = screen.getByLabelText(/Estimate IDs/);
    await user.clear(estimates);
    await user.type(estimates, ids.slice(24).join(", "));
    await user.click(apply);
    expect(onApply).toHaveBeenLastCalledWith(expect.objectContaining({ variables: ids.slice(24), years: [2019] }));
  });

  it("does not offer a for/in text box", async () => {
    const user = userEvent.setup({ delay: null });
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={async () => true} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    expect(screen.queryByLabelText(/for=/i)).toBeNull();
    expect(screen.queryByRole("textbox", { name: /for|in clause/i })).toBeNull();
    expect(screen.getByLabelText(/Springfield city, Illinois/)).toBeTruthy();
  });

  it("marks the geography group invalid when the API names geographies", async () => {
    const user = userEvent.setup({ delay: null });
    const view = render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={async () => true} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    view.rerender(
      <PlanStrip
        result={result}
        busy={false}
        error="geography override requires an executable GEOID"
        field="geographies"
        onApply={async () => true}
        onClearError={() => undefined}
      />,
    );
    const geos = screen.getByRole("group", { name: "Geography" });
    await waitFor(() => expect(geos.getAttribute("aria-invalid")).toBe("true"));
    expect(geos.getAttribute("aria-describedby")).toBe("plan-error-geographies");
    expect(screen.getByRole("alert").textContent).toBe("geography override requires an executable GEOID");
    expect(document.activeElement).toBe(geos);
  });

  it("does not apply with every geography unchecked", async () => {
    const user = userEvent.setup({ delay: null });
    const onApply = vi.fn(async () => true);
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={onApply} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    await user.click(screen.getByLabelText(/Springfield city, Missouri/));
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toBe("Select at least one geography");
    expect(screen.getByRole("group", { name: "Geography" }).getAttribute("aria-invalid")).toBe("true");
  });

  it("does not apply an empty years field", async () => {
    const user = userEvent.setup({ delay: null });
    const onApply = vi.fn(async () => true);
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={onApply} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    await user.clear(screen.getByLabelText("Requested years"));
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Requested years").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByRole("alert").textContent).toBe("Enter years as 2024 or 2017-2023");
  });

  it("does not apply an empty table field", async () => {
    const user = userEvent.setup({ delay: null });
    const onApply = vi.fn(async () => true);
    render(
      <PlanStrip result={result} busy={false} error="" field="" onApply={onApply} onClearError={() => undefined} />,
    );
    await user.click(screen.getByRole("button", { name: "Edit plan" }));
    await user.clear(screen.getByLabelText("Table"));
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(onApply).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Table").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByRole("alert").textContent).toBe("Enter a table ID");
  });
});
