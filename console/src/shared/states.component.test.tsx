import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ApiError } from "../api/client";
import { Empty, ErrorBox, Loading } from "./states";

afterEach(cleanup);

describe("view states", () => {
  it("shows a degraded service with its request ID, not a generic error", () => {
    render(<ErrorBox error={new ApiError(503, "service_unavailable", "This service is not available right now.", "req-42")} />);
    expect(screen.getByRole("alert").textContent).toContain("Service unavailable");
    expect(screen.getByText("req-42")).toBeTruthy();
  });

  it("shows a normal error for a client mistake", () => {
    render(<ErrorBox error={new ApiError(422, "validation_error", "horizon must be at least 1", "req-7")} />);
    expect(screen.getByRole("alert").textContent).toContain("Something went wrong");
  });

  it("marks loading as busy and explains an empty view", () => {
    const { container } = render(<><Loading label="Scoring meters" /><Empty>No meters to inspect.</Empty></>);
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
    expect(screen.getByText("No meters to inspect.")).toBeTruthy();
  });
});
