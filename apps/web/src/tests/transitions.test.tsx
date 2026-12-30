import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  PageTransition,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  ViewTransition,
} from "@neuroquant/ui";
import AppTemplate from "@/app/[locale]/(app)/template";
import AuthTemplate from "@/app/[locale]/(auth)/template";

describe("PageTransition and ViewTransition", () => {
  it("supports fade, fade-up, and none variants with data-transition attribute", () => {
    const { rerender, container } = render(
      <PageTransition>
        <div>App view</div>
      </PageTransition>
    );

    expect(container.firstElementChild).toHaveAttribute("data-transition", "fade");
    expect(container.firstElementChild).toHaveClass("ds-page-transition-fade");

    rerender(
      <PageTransition variant="fade-up">
        <div>Auth view</div>
      </PageTransition>
    );
    expect(container.firstElementChild).toHaveAttribute("data-transition", "fade-up");
    expect(container.firstElementChild).toHaveClass("ds-page-transition");

    rerender(
      <PageTransition variant="none">
        <div>Static view</div>
      </PageTransition>
    );
    expect(container.firstElementChild).toHaveAttribute("data-transition", "none");
    expect(container.firstElementChild).not.toHaveClass("ds-page-transition");
    expect(container.firstElementChild).not.toHaveClass("ds-page-transition-fade");
  });

  it("renders ViewTransition and TabsContent with ds-view-transition", () => {
    render(
      <>
        <ViewTransition data-testid="view-box">Panel</ViewTransition>
        <Tabs defaultValue="a">
          <TabsList>
            <TabsTrigger value="a">Tab A</TabsTrigger>
          </TabsList>
          <TabsContent value="a" data-testid="tab-panel">
            Content A
          </TabsContent>
        </Tabs>
      </>
    );

    expect(screen.getByTestId("view-box")).toHaveClass("ds-view-transition");
    expect(screen.getByTestId("tab-panel")).toHaveClass("ds-view-transition");
  });

  it("wraps AppTemplate and AuthTemplate routes with GPU transition wrappers", () => {
    const { container: appContainer } = render(
      <AppTemplate>
        <span>Dashboard</span>
      </AppTemplate>
    );
    expect(appContainer.firstElementChild).toHaveAttribute("data-transition", "fade");
    expect(screen.getByText("Dashboard")).toBeInTheDocument();

    const { container: authContainer } = render(
      <AuthTemplate>
        <span>Login</span>
      </AuthTemplate>
    );
    expect(authContainer.firstElementChild).toHaveAttribute("data-transition", "fade-up");
    expect(screen.getByText("Login")).toBeInTheDocument();
  });
});
