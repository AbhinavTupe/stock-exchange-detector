"""Opt-in browser verification for the dashboard's rolling-minute charts."""

import os
from datetime import datetime
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_BROWSER_TESTS") != "1",
    reason="set RUN_BROWSER_TESTS=1 to run the real-browser dashboard check",
)

BASE_URL = os.getenv("BROWSER_TEST_BASE_URL", "http://127.0.0.1:8000")
SCREENSHOT_DIRECTORY = Path(__file__).resolve().parents[1] / "reports" / "browser_check"
VIEWPORTS = ((1280, 800), (390, 800))


def test_minute_charts_render_in_browser() -> None:
    from playwright.sync_api import sync_playwright

    checks: list[tuple[str, bool, str]] = []
    console_errors: list[str] = []
    failed_responses: list[str] = []
    SCREENSHOT_DIRECTORY.mkdir(parents=True, exist_ok=True)

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append((name, passed, detail))
        print(f"{'PASS' if passed else 'FAIL'} {name}{': ' + detail if detail else ''}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.on(
            "console",
            lambda message: console_errors.append(message.text)
            if message.type == "error"
            else None,
        )
        page.on("pageerror", lambda error: console_errors.append(str(error)))
        page.on(
            "response",
            lambda response: failed_responses.append(
                f"{response.status} {response.url}"
            )
            if response.status >= 400
            else None,
        )

        for width, height in VIEWPORTS:
            page.set_viewport_size({"width": width, "height": height})
            page.goto(f"{BASE_URL}/dashboard/", wait_until="networkidle")
            page.locator("#anomaly-graphs-range").select_option("24")
            page.locator("#anomaly-graph-range").wait_for()
            page.wait_for_function(
                """() => {
                    const range = document.querySelector("#anomaly-graph-range");
                    return range?.textContent.includes("Last 24 hours")
                        && ["cpu", "ram", "tps"].every((metric) => {
                            const canvas = document.querySelector(
                                `#phase11-18-${metric}-chart`
                            );
                            return canvas && canvas.width > 0 && canvas.height > 0;
                        });
                }"""
            )

            check(
                f"{width}x{height}: selected Last 24 hours",
                page.locator("#anomaly-graphs-range").input_value() == "24"
                and "Last 24 hours" in page.locator("#anomaly-graph-range").inner_text(),
            )

            response = page.request.get(
                f"{BASE_URL}/api/experimental/live/anomaly-graphs?range_hours=24"
            )
            check(
                f"{width}x{height}: range API response",
                response.ok,
                f"HTTP {response.status}",
            )
            if not response.ok:
                page.locator(".anomaly-graphs-section").screenshot(
                    path=str(SCREENSHOT_DIRECTORY / f"minute_charts_{width}x{height}.png")
                )
                continue
            payload = response.json()

            for metric in ("cpu", "ram", "tps"):
                points = payload["metrics"][metric]
                evaluations = sum(point["evaluations"] for point in points)
                canvas = page.locator(f"#phase11-18-{metric}-chart")
                canvas_content = canvas.evaluate(
                    """(element) => {
                        const context = element.getContext("2d");
                        const pixels = context.getImageData(
                            0, 0, element.width, element.height
                        ).data;
                        let paintedPixels = 0;
                        for (let index = 3; index < pixels.length; index += 4) {
                            if (pixels[index] !== 0) paintedPixels += 1;
                        }
                        return {
                            width: element.width,
                            height: element.height,
                            paintedPixels
                        };
                    }"""
                )
                check(
                    f"{width}x{height}: {metric.upper()} chart has canvas data",
                    canvas_content["width"] > 0
                    and canvas_content["height"] > 0
                    and canvas_content["paintedPixels"] > 0,
                    f"{canvas_content['paintedPixels']} painted pixels",
                )
                check(
                    f"{width}x{height}: {metric.upper()} has evaluations",
                    evaluations > 0,
                    f"{evaluations} evaluations in {len(points)} minute points",
                )

            cpu_points = payload["metrics"]["cpu"]
            cpu_high_points = sum(point["high_count"] for point in cpu_points)
            cpu_high_markers = sum(
                marker["metric"] == "cpu" and marker["status"] == "HIGH_ANOMALY"
                for marker in payload["markers"]["detections"]
            )
            check(
                f"{width}x{height}: CPU HIGH bars match API markers",
                cpu_high_points == cpu_high_markers,
                f"{cpu_high_points} chart points / {cpu_high_markers} API markers",
            )
            check(
                f"{width}x{height}: expected CPU HIGH count",
                cpu_high_markers == 58,
                f"got {cpu_high_markers}, expected 58",
            )

            cpu_canvas = page.locator("#phase11-18-cpu-chart")
            cpu_canvas.scroll_into_view_if_needed()
            high_marker = next(
                (
                    marker
                    for marker in payload["markers"]["detections"]
                    if marker["metric"] == "cpu"
                    and marker["status"] == "HIGH_ANOMALY"
                ),
                None,
            )
            expected_minute_high_count = 0
            if high_marker is not None:
                range_start = datetime.fromisoformat(
                    payload["range_start_utc"].replace("Z", "+00:00")
                )
                marker_time = datetime.fromisoformat(
                    high_marker["timestamp_utc"].replace("Z", "+00:00")
                )
                range_seconds = 24 * 60 * 60
                marker_position = (marker_time - range_start).total_seconds() / range_seconds
                point_index = min(int(marker_position * len(cpu_points)), len(cpu_points) - 1)
                expected_minute_high_count = cpu_points[point_index]["high_count"]
                cpu_canvas.evaluate(
                    """(canvas, markerPosition) => {
                        const container = canvas.parentElement;
                        const markerX = 34 + markerPosition * (canvas.clientWidth - 42);
                        container.scrollLeft = Math.max(
                            0,
                            markerX - container.clientWidth / 2
                        );
                    }""",
                    marker_position,
                )
            box = cpu_canvas.bounding_box()
            assert box is not None
            pointer_x = box["x"] + (
                34 + marker_position * (box["width"] - 42)
                if high_marker is not None
                else 40
            )
            page.mouse.move(pointer_x, box["y"] + box["height"] / 2)
            tooltip = cpu_canvas.get_attribute("title") or ""
            check(
                f"{width}x{height}: chart tooltip",
                "CPU" in tooltip
                and (
                    f"HIGH {expected_minute_high_count}" in tooltip
                    and "PHASE 11.18" in tooltip
                    if high_marker is not None
                    else "HIGH " in tooltip
                ),
                tooltip,
            )

            standard_legend = page.locator(".anomaly-chart-legend").first.inner_text()
            marker_legend = page.locator(
                "#phase11-18-cpu-marker-legend"
            ).inner_text()
            check(
                f"{width}x{height}: chart legend",
                all(label in standard_legend for label in ("HIGH", "LOW", "Zero flags")),
                standard_legend,
            )
            check(
                f"{width}x{height}: CPU marker legend",
                "PHASE 11.18" in marker_legend,
                marker_legend or "empty",
            )

            layout = page.locator(".anomaly-graphs-section").evaluate(
                """(section) => {
                    const rect = (element) => {
                        const box = element.getBoundingClientRect();
                        return {left: box.left, right: box.right, top: box.top, bottom: box.bottom};
                    };
                    const overlaps = (a, b) =>
                        a.left < b.right && a.right > b.left
                        && a.top < b.bottom && a.bottom > b.top;
                    const heading = section.querySelector(".section-heading > div");
                    const range = section.querySelector(".analysis-range-control");
                    const headerOverlap = overlaps(rect(heading), rect(range));
                    const panelElements = [...section.querySelectorAll(
                        ".chart-panel .panel-heading, .chart-panel .anomaly-chart-wrap, " +
                        ".chart-panel .anomaly-minute-axis, .chart-panel .anomaly-chart-legend, " +
                        ".chart-panel .chart-marker-legend"
                    )].filter((element) => element.getBoundingClientRect().height > 0);
                    let chartContentOverlap = false;
                    for (let first = 0; first < panelElements.length; first += 1) {
                        for (let second = first + 1; second < panelElements.length; second += 1) {
                            if (
                                panelElements[first].closest(".chart-panel")
                                    === panelElements[second].closest(".chart-panel")
                                && overlaps(rect(panelElements[first]), rect(panelElements[second]))
                            ) {
                                chartContentOverlap = true;
                            }
                        }
                    }
                    return {
                        viewportWidth: window.innerWidth,
                        documentWidth: document.documentElement.scrollWidth,
                        sectionLeft: rect(section).left,
                        sectionRight: rect(section).right,
                        headerOverlap,
                        chartContentOverlap,
                        overflowElements: [...document.querySelectorAll("body *")]
                            .filter((element) => (
                                !element.closest(".anomaly-chart-wrap")
                                && element.getBoundingClientRect().right > window.innerWidth + 1
                            ))
                            .slice(0, 8)
                            .map((element) => ({
                                tag: element.tagName,
                                id: element.id,
                                className: typeof element.className === "string"
                                    ? element.className
                                    : "",
                                right: Math.round(element.getBoundingClientRect().right),
                                width: Math.round(element.getBoundingClientRect().width)
                            }))
                    };
                }"""
            )
            check(
                f"{width}x{height}: no horizontal overflow",
                layout["documentWidth"] <= layout["viewportWidth"],
                f"document {layout['documentWidth']}px / viewport {layout['viewportWidth']}px",
            )
            check(
                f"{width}x{height}: no chart/header overlap",
                not layout["headerOverlap"]
                and not layout["chartContentOverlap"]
                and layout["sectionLeft"] >= 0
                and layout["sectionRight"] <= layout["viewportWidth"],
                str(layout),
            )

            screenshot = SCREENSHOT_DIRECTORY / f"minute_charts_{width}x{height}.png"
            page.locator(".anomaly-graphs-section").screenshot(path=str(screenshot))
            print(f"SCREENSHOT {screenshot} ({screenshot.stat().st_size} bytes)")

        check("no browser console errors", not console_errors, "; ".join(console_errors))
        check("no failed browser requests", not failed_responses, "; ".join(failed_responses))
        browser.close()

    failures = [f"{name}: {detail}" for name, passed, detail in checks if not passed]
    assert not failures, "\n".join(failures)
