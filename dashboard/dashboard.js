"use strict";

(() => {
  const REFRESH_MS = 3000;
  const LIVE_REFRESH_MS = 1000;
  const REQUEST_TIMEOUT_MS = 5000;
  const STALE_AFTER_MS = 10000;
  const TELEMETRY_LIMIT = 60;
  const EVENT_LIMIT = 100;
  let refreshTimer = null;
  let liveRefreshTimer = null;
  let liveRefreshInProgress = false;
  let statusRequestInProgress = false;
  let monitorRefreshTimer = null;
  let monitorRequestInProgress = false;
  let injectionMonitorGeneration = 0;
  let activeController = null;
  let liveController = null;
  let refreshInProgress = false;
  let freshnessTimer = null;
  let pageDisposed = false;
  let latestSampleTimestamp = null;
  let lastSampleAdvancedAt = null;
  let telemetryDisconnected = false;
  let simulationSpeed = 1;
  let currentSamples = [];
  let currentInjectionMonitor = null;
  let currentInjectionId = null;
  let historyController = null;
  let historyRequestNumber = 0;
  let currentHistory = null;
  let anomalyGraphData = null;
  let anomalyGraphRequestNumber = 0;
  let anomalyGraphLastFetchedAt = 0;
  let injectionRequestUiState = null;

  const byId = (id) => document.getElementById(id);
  const statusElement = byId("connection-status");
  const statusLabel = byId("connection-label");
  const errorNotice = byId("error-notice");
  const staleNotice = byId("stale-notice");
  const injectionForm = byId("injection-form");
  const injectionError = byId("injection-error");
  const injectionStartButton = byId("injection-start");
  const injectionStopButton = byId("injection-stop");
  let injectionRequestInProgress = false;

  function setStatus(state, label) {
    statusElement.className = `connection is-${state}`;
    statusLabel.textContent = label;
  }

  function formatTimestamp(value, options = {}) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Invalid timestamp";
    return new Intl.DateTimeFormat("en-IN", {
      timeZone: "Asia/Kolkata",
      year: "numeric",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
      ...options,
    }).format(date);
  }

  function formatNumber(value, digits = 1) {
    return typeof value === "number" && Number.isFinite(value)
      ? value.toLocaleString("en-IN", { maximumFractionDigits: digits })
      : "—";
  }

  function titleCase(value) {
    if (typeof value !== "string" || !value.trim()) return "Unknown context";
    return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
  }

  function contextLabel(context) {
    if (!context || typeof context !== "object") return "Context unavailable";
    const profile = titleCase(context.workload_profile);
    const session = context.market_session ? ` · ${context.market_session}` : "";
    const marketState = typeof context.market_state === "string"
      ? ` · ${titleCase(context.market_state)}`
      : "";
    const injected = context.anomaly_injected === true ? " · DEMO INJECTED" : "";
    return `${profile}${session}${marketState}${injected}`;
  }

  function setEmptyChartVisibility(samples) {
    const empty = samples.length === 0;
    ["cpu", "ram", "throughput"].forEach((metric) => {
      byId(`${metric}-empty`).hidden = !empty;
    });
  }

  function drawChart(canvasId, samples, valueKey, color, maxValue = null, annotations = null) {
    const canvas = byId(canvasId);
    const bounds = canvas.getBoundingClientRect();
    if (bounds.width < 1 || bounds.height < 1) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);

    const width = bounds.width;
    const height = bounds.height;
    const padding = { top: 10, right: 7, bottom: 8, left: 34 };
    const plotWidth = width - padding.left - padding.right;
    const plotHeight = height - padding.top - padding.bottom;
    const sampleTimes = samples.map((sample) => new Date(sample.timestamp_utc).getTime());
    const timeMinimum = Math.min(...sampleTimes.filter(Number.isFinite));
    const timeMaximum = Math.max(...sampleTimes.filter(Number.isFinite));
    const xForSample = (sample, index) => {
      const sampleTime = new Date(sample.timestamp_utc).getTime();
      if (Number.isFinite(sampleTime) && timeMaximum > timeMinimum) {
        return padding.left + ((sampleTime - timeMinimum) / (timeMaximum - timeMinimum)) * plotWidth;
      }
      return padding.left + (samples.length < 2 ? plotWidth / 2 : (index / (samples.length - 1)) * plotWidth);
    };
    const values = samples
      .map((sample) => sample[valueKey])
      .filter((value) => typeof value === "number" && Number.isFinite(value));
    context.clearRect(0, 0, width, height);
    if (values.length === 0) return;

    let minimum = 0;
    let maximum = maxValue ?? Math.max(...values);
    if (maxValue === null) {
      maximum = Math.max(10, Math.ceil(maximum / 10) * 10);
    }
    if (maximum <= minimum) maximum = minimum + 1;

    if (annotations?.injectionStart && annotations?.injectionEnd && timeMaximum > timeMinimum) {
      const start = new Date(annotations.injectionStart).getTime();
      const end = new Date(annotations.injectionEnd).getTime();
      if (Number.isFinite(start) && Number.isFinite(end)) {
        const x1 = padding.left + (Math.max(timeMinimum, start) - timeMinimum) / (timeMaximum - timeMinimum) * plotWidth;
        const x2 = padding.left + (Math.min(timeMaximum, end) - timeMinimum) / (timeMaximum - timeMinimum) * plotWidth;
        if (x2 >= x1) {
          context.fillStyle = "rgba(255, 191, 105, .16)";
          context.fillRect(x1, padding.top, Math.max(2, x2 - x1), plotHeight);
        }
      }
    }

    context.font = '9px "DM Mono", Consolas, monospace';
    context.textAlign = "right";
    context.textBaseline = "middle";
    for (let tick = 0; tick <= 4; tick += 1) {
      const ratioY = tick / 4;
      const y = padding.top + plotHeight * ratioY;
      const label = maximum * (1 - ratioY);
      context.fillStyle = "#52657c";
      context.fillText(`${Math.round(label)}`, padding.left - 8, y);
      context.beginPath();
      context.strokeStyle = "rgba(130, 147, 168, .13)";
      context.lineWidth = 1;
      context.moveTo(padding.left, Math.round(y) + 0.5);
      context.lineTo(width - padding.right, Math.round(y) + 0.5);
      context.stroke();
    }

    context.beginPath();
    let plotted = 0;
    samples.forEach((sample, index) => {
      const value = sample[valueKey];
      if (typeof value !== "number" || !Number.isFinite(value)) return;
      const x = xForSample(sample, index);
      const y = padding.top + (1 - Math.min(value, maximum) / maximum) * plotHeight;
      if (plotted === 0) context.moveTo(x, y);
      else context.lineTo(x, y);
      plotted += 1;
    });
    if (plotted > 0) {
      context.strokeStyle = color;
      context.lineWidth = 2;
      context.lineJoin = "round";
      context.lineCap = "round";
      context.stroke();
    }
    (annotations?.detections || []).forEach((detection) => {
      const when = new Date(detection.timestamp_utc).getTime();
      if (!Number.isFinite(when) || when < timeMinimum || when > timeMaximum) return;
      const x = timeMaximum === timeMinimum
        ? padding.left + plotWidth / 2
        : padding.left + ((when - timeMinimum) / (timeMaximum - timeMinimum)) * plotWidth;
      context.beginPath();
      const detector = String(detection.detector || "").toLowerCase();
      context.strokeStyle = detector.includes("isolation")
        ? "#a68bfa"
        : detector.includes("11.10")
          ? "#ffbf69"
          : detection.status === "LOW_ANOMALY"
            ? "#70a9ff"
            : "#ff747e";
      context.lineWidth = detector.includes("11.10") ? 1 : 1.5;
      context.setLineDash(detector.includes("isolation") ? [2, 2] : []);
      context.moveTo(x, padding.top);
      context.lineTo(x, padding.top + plotHeight);
      context.stroke();
      context.setLineDash([]);
    });
    (annotations?.groundTruth || []).forEach((marker) => {
      const when = new Date(marker.timestamp_utc).getTime();
      if (!Number.isFinite(when) || when < timeMinimum || when > timeMaximum) return;
      const x = timeMaximum === timeMinimum
        ? padding.left + plotWidth / 2
        : padding.left + ((when - timeMinimum) / (timeMaximum - timeMinimum)) * plotWidth;
      context.beginPath();
      context.strokeStyle = "#ffbf69";
      context.lineWidth = 1.5;
      context.setLineDash([4, 3]);
      context.moveTo(x, padding.top);
      context.lineTo(x, padding.top + plotHeight);
      context.stroke();
      context.setLineDash([]);
    });
  }

  function detectorMarkerLabel(marker) {
    const direction = marker.status === "HIGH_ANOMALY" || marker.status === "LOW_ANOMALY"
      ? ` · ${marker.status.replace("_ANOMALY", "")}`
      : "";
    const timestamp = formatTimestamp(marker.timestamp_utc);
    if (marker.result_granularity === "bucket-level") {
      return `${marker.detector} · ${marker.metric.toUpperCase()}${direction} · bucket-level result at ${timestamp} IST · processed ${formatMonitorTimestamp(marker.processing_timestamp_utc)}`;
    }
    return `${marker.detector} · ${marker.metric.toUpperCase()}${direction} · evaluation at ${timestamp} IST`;
  }

  function drawAnomalyMinuteChart(metric, points, detections, groundTruth) {
    const canvas = byId(`phase11-18-${metric}-chart`);
    const container = canvas.parentElement;
    const rangeWidth = Math.max(container.clientWidth, points.length * 3);
    container.style.overflowX = rangeWidth > container.clientWidth ? "auto" : "hidden";
    canvas.style.width = `${rangeWidth}px`;
    const bounds = canvas.getBoundingClientRect();
    if (bounds.width < 1 || bounds.height < 1 || points.length === 0) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);

    const padding = { top: 10, right: 8, bottom: 8, left: 34 };
    const plotWidth = bounds.width - padding.left - padding.right;
    const plotHeight = bounds.height - padding.top - padding.bottom;
    const maximum = Math.max(
      4,
      ...points.map((point) => point.high_count + point.low_count),
    );
    context.clearRect(0, 0, bounds.width, bounds.height);
    context.font = '9px "DM Mono", Consolas, monospace';
    context.textAlign = "right";
    context.textBaseline = "middle";
    for (let tick = 0; tick <= 4; tick += 1) {
      const ratioY = tick / 4;
      const y = padding.top + plotHeight * ratioY;
      context.fillStyle = "#52657c";
      context.fillText(String(Math.round(maximum * (1 - ratioY))), padding.left - 8, y);
      context.beginPath();
      context.strokeStyle = "rgba(130, 147, 168, .13)";
      context.lineWidth = 1;
      context.moveTo(padding.left, Math.round(y) + 0.5);
      context.lineTo(bounds.width - padding.right, Math.round(y) + 0.5);
      context.stroke();
    }

    const step = plotWidth / points.length;
    const barWidth = Math.max(1, Math.min(7, step * 0.72));
    points.forEach((point, index) => {
      const center = padding.left + (index + 0.5) * step;
      const high = point.high_count || 0;
      const low = point.low_count || 0;
      const flagged = high + low;
      if (flagged > 0) {
        const lowHeight = (low / maximum) * plotHeight;
        const highHeight = (high / maximum) * plotHeight;
        context.fillStyle = "#70a9ff";
        context.fillRect(
          center - barWidth / 2,
          padding.top + plotHeight - lowHeight,
          barWidth,
          Math.max(lowHeight, low ? 1 : 0),
        );
        context.fillStyle = "#ff747e";
        context.fillRect(
          center - barWidth / 2,
          padding.top + plotHeight - lowHeight - highHeight,
          barWidth,
          Math.max(highHeight, high ? 1 : 0),
        );
      } else if (point.state === "EVALUATED" || point.state === "MIXED") {
        context.beginPath();
        context.fillStyle = "#71e0a6";
        context.arc(center, padding.top + plotHeight - 2, 2, 0, Math.PI * 2);
        context.fill();
      }
      if (point.state === "INSUFFICIENT_DATA" || point.state === "MIXED") {
        context.strokeStyle = "#ffbf69";
        context.strokeRect(center - 2.5, padding.top + plotHeight - 9, 5, 5);
      } else if (point.state === "NO_EVALUATIONS") {
        context.beginPath();
        context.strokeStyle = "rgba(82, 101, 124, .45)";
        context.moveTo(center, padding.top + plotHeight - 3);
        context.lineTo(center, padding.top + plotHeight);
        context.stroke();
      }
    });

    const rangeStart = new Date(points[0].timestamp_utc).getTime();
    const rangeEnd = rangeStart + points.length * 60000;
    const markerX = (marker) => {
      const timestamp = new Date(marker.timestamp_utc).getTime();
      if (!Number.isFinite(timestamp) || timestamp < rangeStart || timestamp >= rangeEnd) return null;
      return padding.left + ((timestamp - rangeStart) / (rangeEnd - rangeStart)) * plotWidth;
    };
    detections.forEach((marker) => {
      const x = markerX(marker);
      if (x === null) return;
      const detector = String(marker.detector || "").toLowerCase();
      context.beginPath();
      context.strokeStyle = detector.includes("isolation")
        ? "#a68bfa"
        : detector.includes("11.10")
          ? "#ffbf69"
          : marker.status === "LOW_ANOMALY"
            ? "#70a9ff"
            : "#ff747e";
      context.lineWidth = 1;
      context.setLineDash(detector.includes("isolation") ? [2, 2] : []);
      context.moveTo(x, padding.top);
      context.lineTo(x, padding.top + plotHeight);
      context.stroke();
      context.setLineDash([]);
    });
    groundTruth.forEach((marker) => {
      const x = markerX(marker);
      if (x === null) return;
      context.beginPath();
      context.strokeStyle = "#ffbf69";
      context.lineWidth = 1.5;
      context.setLineDash([4, 3]);
      context.moveTo(x, padding.top);
      context.lineTo(x, padding.top + plotHeight);
      context.stroke();
      context.setLineDash([]);
    });

    canvas.title = `${metric.toUpperCase()} per-minute counts; hover for the selected minute, decision counts, readiness and exact marker timestamps.`;
    canvas.onmousemove = (event) => {
      const rect = canvas.getBoundingClientRect();
      const localX = event.clientX - rect.left - padding.left;
      const index = Math.max(0, Math.min(
        points.length - 1,
        Math.floor((localX / plotWidth) * points.length),
      ));
      const point = points[index];
      const label = formatTimestamp(point.timestamp_utc, {
        year: undefined,
        month: "short",
        day: "2-digit",
        second: undefined,
      });
      const pointStart = new Date(point.timestamp_utc).getTime();
      const nearbyMarkers = [...detections, ...groundTruth].filter((marker) => (
        new Date(marker.timestamp_utc).getTime() >= pointStart
        && new Date(marker.timestamp_utc).getTime() < pointStart + 60000
      ));
      const markerText = nearbyMarkers.map((marker) => (
        marker.label === "ground truth"
          ? `ground truth · ${marker.metric.toUpperCase()} onset at ${marker.timestamp_utc}`
          : detectorMarkerLabel(marker)
      ));
      canvas.title = `${metric.toUpperCase()} · ${label} IST · HIGH ${point.high_count} · LOW ${point.low_count} · ${point.evaluations} evaluations · ${point.state}${markerText.length ? ` · ${markerText.join(" / ")}` : ""}`;
    };

    const axis = byId(`phase11-18-${metric}-axis`);
    const lastMinuteEnd = new Date(rangeEnd - 60000).toISOString();
    const firstLabel = document.createElement("span");
    firstLabel.textContent = `${formatTimestamp(points[0].timestamp_utc, { year: undefined, second: undefined })} IST`;
    const lastLabel = document.createElement("span");
    lastLabel.textContent = `${formatTimestamp(lastMinuteEnd, { year: undefined, second: undefined })} IST`;
    axis.replaceChildren(firstLabel, lastLabel);
  }

  function renderAnomalyMinuteCharts() {
    if (!anomalyGraphData?.metrics) return;
    ["cpu", "ram", "tps"].forEach((metric) => {
      const detections = markersForMetric(metric);
      const groundTruth = (anomalyGraphData.markers?.ground_truth || [])
        .filter((marker) => marker.metric === metric);
      drawAnomalyMinuteChart(
        metric,
        anomalyGraphData.metrics[metric] || [],
        detections,
        groundTruth,
      );
      renderMarkerLegend(
        `phase11-18-${metric}-marker-legend`,
        detections,
        groundTruth,
      );
    });
  }

  function renderMarkerLegend(elementId, detections, groundTruth) {
    const legend = byId(elementId);
    if (!legend) return;
    legend.replaceChildren();
    const detectorClasses = new Map([
      ["PHASE 11.18", "marker-swatch"],
      ["PHASE 11.10", "marker-swatch marker-phase-11-10"],
      ["ISOLATION FOREST", "marker-swatch marker-isolation-forest"],
    ]);
    [...new Set(detections.map((marker) => marker.detector))].forEach((detector) => {
      const item = document.createElement("span");
      const swatch = document.createElement("i");
      swatch.className = detectorClasses.get(detector) || "marker-swatch";
      const metricLabel = detections.find((marker) => marker.detector === detector)?.metric?.toUpperCase();
      const count = detections.filter((marker) => marker.detector === detector).length;
      item.append(swatch, document.createTextNode(`${detector} · ${metricLabel} · ${count} detection marker(s)`));
      item.title = detector === "PHASE 11.10"
        ? `${detector} markers show bucket-level results at simulated bucket end; each entry separately shows processing time.`
        : `${detector} marker(s); hover a timestamp entry for the exact metric and evaluation time.`;
      legend.append(item);
    });
    if (groundTruth.length) {
      const item = document.createElement("span");
      const swatch = document.createElement("i");
      swatch.className = "marker-swatch marker-ground-truth";
      item.append(swatch, document.createTextNode(`ground truth · ${groundTruth[0].metric.toUpperCase()} · ${groundTruth.length} injected onset marker(s)`));
      item.title = "Ground-truth injection onset from the first persisted sample for that targeted metric; this is not detector evaluation time.";
      legend.append(item);
    }
    [...detections.slice(-8), ...groundTruth.slice(-4)].forEach((marker) => {
      const item = document.createElement("span");
      item.textContent = marker.label === "ground truth"
        ? `ground truth · ${marker.metric.toUpperCase()} · ${formatTimestamp(marker.timestamp_utc)} IST`
        : detectorMarkerLabel(marker);
      item.title = marker.label === "ground truth"
        ? `ground truth · injected ${marker.metric.toUpperCase()} onset at ${marker.timestamp_utc}. This is not a detection time.`
        : detectorMarkerLabel(marker);
      legend.append(item);
    });
  }

  function markersForMetric(metric, monitor = currentInjectionMonitor) {
    const detections = (anomalyGraphData?.markers?.detections || [])
      .filter((marker) => marker.metric === metric)
      .map((marker) => ({ ...marker }));
    (monitor?.phase11_18?.decisions || [])
      .filter((decision) => decision.metric === metric
        && (decision.status === "HIGH_ANOMALY" || decision.status === "LOW_ANOMALY"))
      .forEach((decision) => detections.push({
        timestamp_utc: decision.evaluation_timestamp_utc,
        metric,
        detector: "PHASE 11.18",
        status: decision.status,
      }));
    (monitor?.buckets || []).forEach((bucket) => {
      Object.entries(bucket.metrics || {}).forEach(([bucketMetric, decisions]) => {
        if (bucketMetric !== metric) return;
        const decision = decisions.phase11_10;
        if (
          decision
          && (decision.status === "HIGH_ANOMALY" || decision.status === "LOW_ANOMALY")
          && (decision.result_timestamp_utc || decision.window_end_utc || bucket.bucket_end_utc)
        ) {
          detections.push({
            timestamp_utc: decision.result_timestamp_utc
              || decision.window_end_utc
              || bucket.bucket_end_utc,
            processing_timestamp_utc: decision.processing_timestamp_utc
              || decision.detection_timestamp_utc,
            result_granularity: "bucket-level",
            metric,
            detector: "PHASE 11.10",
            status: decision.status,
          });
        }
      });
    });
    const unique = new Map();
    detections.forEach((marker) => {
      if (!marker.timestamp_utc || !marker.detector) return;
      unique.set(`${marker.detector}|${marker.metric}|${marker.timestamp_utc}`, marker);
    });
    return [...unique.values()].sort((left, right) => (
      new Date(left.timestamp_utc) - new Date(right.timestamp_utc)
    ));
  }

  function markersInSampleRange(markers, samples) {
    if (!samples.length) return [];
    const start = new Date(samples[0].timestamp_utc).getTime();
    const end = new Date(samples[samples.length - 1].timestamp_utc).getTime();
    if (!Number.isFinite(start) || !Number.isFinite(end)) return [];
    return markers.filter((marker) => {
      const time = new Date(marker.timestamp_utc).getTime();
      return Number.isFinite(time) && time >= start && time <= end;
    });
  }

  function renderCharts(samples, monitor = currentInjectionMonitor) {
    const chronological = [...samples].reverse();
    setEmptyChartVisibility(samples);
    const chartDefinitions = [
      ["cpu", "cpu-chart", "cpu_utilization_pct", "#41d7cf", 100],
      ["ram", "ram-chart", "ram_utilization_pct", "#70a9ff", 100],
      ["tps", "throughput-chart", "transaction_throughput_tps", "#a68bfa", null],
    ];
    chartDefinitions.forEach(([metric, canvasId, valueKey, color, maxValue]) => {
      const detections = markersInSampleRange(markersForMetric(metric, monitor), chronological);
      const groundTruth = markersInSampleRange(
        (anomalyGraphData?.markers?.ground_truth || [])
          .filter((marker) => marker.metric === metric),
        chronological,
      );
      const annotations = {
        detections,
        groundTruth,
        ...(monitor?.metric_targets?.[metric] ? {
          injectionStart: monitor.first_injected_sample_utc,
          injectionEnd: monitor.last_injected_sample_utc,
        } : {}),
      };
      drawChart(canvasId, chronological, valueKey, color, maxValue, annotations);
      renderMarkerLegend(`${metric}-marker-legend`, detections, groundTruth);
    });
    renderAnomalyMinuteCharts();
  }

  function drawHistoryChart(points) {
    const canvas = byId("history-cpu-chart");
    const bounds = canvas.getBoundingClientRect();
    const context = canvas.getContext("2d");
    if (bounds.width < 1 || bounds.height < 1) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, bounds.width, bounds.height);
    if (points.length === 0) return;

    const padding = { top: 10, right: 8, bottom: 8, left: 36 };
    const plotWidth = bounds.width - padding.left - padding.right;
    const plotHeight = bounds.height - padding.top - padding.bottom;
    context.font = '9px "DM Mono", Consolas, monospace';
    context.textAlign = "right";
    context.textBaseline = "middle";
    for (let tick = 0; tick <= 4; tick += 1) {
      const ratioY = tick / 4;
      const y = padding.top + plotHeight * ratioY;
      context.fillStyle = "#52657c";
      context.fillText(String(Math.round(100 * (1 - ratioY))), padding.left - 8, y);
      context.beginPath();
      context.strokeStyle = "rgba(130, 147, 168, .13)";
      context.moveTo(padding.left, Math.round(y) + 0.5);
      context.lineTo(bounds.width - padding.right, Math.round(y) + 0.5);
      context.stroke();
    }

    context.beginPath();
    points.forEach((point, index) => {
      const x = padding.left + (points.length < 2
        ? plotWidth / 2
        : (index / (points.length - 1)) * plotWidth);
      const y = padding.top + (1 - Math.min(point.cpu_mean_pct, 100) / 100) * plotHeight;
      if (index === 0) context.moveTo(x, y);
      else context.lineTo(x, y);
    });
    context.strokeStyle = "#41d7cf";
    context.lineWidth = 2;
    context.lineJoin = "round";
    context.lineCap = "round";
    context.stroke();
  }

  function renderHistoryUnavailable(message) {
    currentHistory = null;
    byId("history-cpu").textContent = "—";
    byId("history-ram").textContent = "—";
    byId("history-throughput").textContent = "—";
    byId("history-period").textContent = message;
    byId("history-coverage").textContent = "No historical coverage result is available.";
    byId("history-axis-start").textContent = "—";
    byId("history-axis-end").textContent = "—";
    byId("history-chart-empty").hidden = false;
    drawHistoryChart([]);
  }

  function renderHistory(history) {
    currentHistory = history;
    const requestedDays = Number(byId("history-days").value);
    const start = formatTimestamp(history.requested_start_utc, {
      year: "numeric", second: undefined,
    });
    const end = formatTimestamp(history.as_of_utc, {
      year: "numeric", second: undefined,
    });
    byId("history-period").textContent = `${requestedDays}-day window · ${start} to ${end} IST`;
    const coverage = history.coverage;
    const coverageText = coverage.sample_count === 0
      ? `No reference samples are available in this ${requestedDays}-day window.`
      : `${formatNumber(coverage.sample_count, 0)} of ${formatNumber(coverage.expected_sample_count, 0)} expected one-minute samples · ${formatNumber(coverage.coverage_pct, 1)}% sample coverage · ${history.status} history`;
    const observedRange = coverage.first_sample_utc && coverage.last_sample_utc
      ? ` · Observed ${formatTimestamp(coverage.first_sample_utc, { year: undefined, second: undefined })}–${formatTimestamp(coverage.last_sample_utc, { year: undefined, second: undefined })} IST`
      : "";
    byId("history-coverage").textContent = `${history.synthetic_label} · isolated ${history.source}${observedRange} · ${coverageText}`;

    const means = history.means || {};
    byId("history-cpu").textContent = formatNumber(means.cpu, 2);
    byId("history-ram").textContent = formatNumber(means.ram, 2);
    byId("history-throughput").textContent = formatNumber(means.throughput, 1);
    const points = Array.isArray(history.daily_series) ? history.daily_series : [];
    byId("history-chart-empty").hidden = points.length > 0;
    if (points.length === 0) {
      byId("history-chart-empty").textContent = "No historical samples in this period.";
    }
    byId("history-axis-start").textContent = points[0]?.local_date || "—";
    byId("history-axis-end").textContent = points.at(-1)?.local_date || "—";
    drawHistoryChart(points);
  }

  async function loadHistory() {
    historyController?.abort();
    const controller = new AbortController();
    historyController = controller;
    const requestNumber = ++historyRequestNumber;
    const days = byId("history-days").value;
    const error = byId("history-error");
    error.hidden = true;
    try {
      const history = await fetchJson(`/api/history?days=${encodeURIComponent(days)}`, controller.signal);
      if (requestNumber !== historyRequestNumber) return;
      if (
        history.days !== Number(days)
        || !history.coverage
        || !history.means
        || !Array.isArray(history.daily_series)
      ) {
        throw new Error("The API returned an unexpected historical response.");
      }
      renderHistory(history);
    } catch (requestError) {
      if (requestError.name === "AbortError" || requestNumber !== historyRequestNumber) return;
      renderHistoryUnavailable(`Historical ${days}-day view unavailable.`);
      error.textContent = `Unable to load historical reference data: ${requestError.message}`;
      error.hidden = false;
    } finally {
      if (requestNumber === historyRequestNumber) historyController = null;
    }
  }

  async function loadAnomalyGraphs(signal, force = false) {
    if (!force && Date.now() - anomalyGraphLastFetchedAt < 15000) return;
    const requestNumber = ++anomalyGraphRequestNumber;
    const rangeHours = Number(byId("anomaly-graphs-range").value);
    const error = byId("anomaly-graphs-error");
    error.hidden = true;
    anomalyGraphLastFetchedAt = Date.now();
    try {
      const response = await fetchJson(
        `/api/experimental/live/anomaly-graphs?range_hours=${encodeURIComponent(rangeHours)}`,
        signal,
      );
      if (requestNumber !== anomalyGraphRequestNumber) return;
      if (
        response.range_hours !== rangeHours
        || response.timezone !== "Asia/Kolkata"
        || !response.metrics
        || !["cpu", "ram", "tps"].every((metric) => (
          Array.isArray(response.metrics[metric])
          && response.metrics[metric].length === rangeHours * 60
        ))
        || !Array.isArray(response.markers?.detections)
        || !Array.isArray(response.markers?.ground_truth)
      ) {
        throw new Error("The API returned an unexpected anomaly graph response.");
      }
      anomalyGraphData = response;
      const rangeEndInclusive = new Date(
        new Date(response.range_end_utc).getTime() - 60000,
      ).toISOString();
      byId("anomaly-graph-range").textContent = (
        `Last ${rangeHours} ${rangeHours === 1 ? "hour" : "hours"}: ${formatTimestamp(response.range_start_utc)} – `
        + `${formatTimestamp(rangeEndInclusive)} Asia/Kolkata · all times shown in IST`
      );
      renderCharts(currentSamples);
    } catch (requestError) {
      if (requestError.name === "AbortError" || requestNumber !== anomalyGraphRequestNumber) return;
      error.textContent = `Unable to load stored Phase 11.18 anomaly graphs: ${requestError.message}`;
      error.hidden = false;
    }
  }

  function renderLatestSample(sample) {
    if (!sample) {
      byId("latest-cpu").textContent = "—";
      byId("latest-ram").textContent = "—";
      byId("latest-throughput").textContent = "—";
      byId("latest-context").textContent = "No telemetry available";
      byId("cpu-caption").textContent = "No telemetry yet";
      byId("ram-caption").textContent = "No telemetry yet";
      byId("throughput-caption").textContent = "No telemetry yet";
      byId("latest-timestamp").textContent = "Timestamp unavailable";
      return;
    }
    byId("latest-cpu").textContent = formatNumber(sample.cpu_utilization_pct, 2);
    byId("latest-ram").textContent = formatNumber(sample.ram_utilization_pct, 2);
    byId("latest-throughput").textContent = formatNumber(sample.transaction_throughput_tps, 0);
    byId("latest-context").textContent = contextLabel(sample.workload_context);
    byId("cpu-caption").textContent = sample.source_label || "Source unavailable";
    byId("ram-caption").textContent = sample.source_label || "Source unavailable";
    byId("throughput-caption").textContent = sample.source_label || "Source unavailable";
    byId("latest-timestamp").textContent = `${formatTimestamp(sample.timestamp_utc)} IST`;
  }

  function renderTelemetry(samples) {
    currentSamples = Array.isArray(samples) ? samples.slice(0, TELEMETRY_LIMIT) : [];
    const latest = currentSamples[0] ?? null;
    const previousTimestamp = latestSampleTimestamp;
    const hasAdvanced = latest?.timestamp_utc && latest.timestamp_utc !== previousTimestamp;
    if (hasAdvanced) lastSampleAdvancedAt = Date.now();
    telemetryDisconnected = false;
    if (latest && !hasAdvanced) {
      latestSampleTimestamp = latest.timestamp_utc;
      updateFreshness();
      return;
    }
    renderLatestSample(latest);
    byId("sample-count").textContent = String(currentSamples.length);
    latestSampleTimestamp = latest?.timestamp_utc ?? null;

    const rows = [...currentSamples].reverse();
    const tbody = byId("telemetry-rows");
    if (rows.length === 0) {
      tbody.innerHTML = '<tr><td class="empty-cell" colspan="5">No persisted telemetry samples are available.</td></tr>';
    } else {
      tbody.replaceChildren(...rows.map((sample, index) => {
        const row = document.createElement("tr");
        const context = sample.workload_context || {};
        const injectionId = context.demo_injection_id;
        const session = context.session_phase || context.market_session || "session unavailable";
        const injection = injectionId
          ? `INJECTED · ${injectionId}`
          : context.anomaly_injected
            ? "INJECTED · ID unavailable"
            : "NORMAL";
        const cells = [
          [formatTimestamp(sample.timestamp_utc, { year: undefined, month: "short", day: "2-digit" }), "sample-time"],
          [`${formatNumber(sample.cpu_utilization_pct, 2)}%`, "numeric cpu-cell"],
          [`${formatNumber(sample.ram_utilization_pct, 2)}%`, "numeric"],
          [formatNumber(sample.transaction_throughput_tps, 0), "numeric"],
          [`${titleCase(session)} · ${injection}`, "context-cell"],
        ];
        row.className = [
          injectionId || context.anomaly_injected ? "telemetry-row-injected" : "",
          index === rows.length - 1 ? "telemetry-row-latest" : "",
        ].filter(Boolean).join(" ");
        row.dataset.timestamp = sample.timestamp_utc;
        cells.forEach(([value, className]) => {
          const cell = document.createElement("td");
          cell.className = className;
          cell.textContent = value;
          row.append(cell);
        });
        return row;
      }));
    }
    renderCharts(currentSamples);
    updateFreshness();
  }

  function renderEvents(events) {
    const list = byId("event-list");
    const items = Array.isArray(events) ? events : [];
    byId("event-count").textContent = `${items.length} ${items.length === 1 ? "event" : "events"}`;
    if (items.length === 0) {
      list.innerHTML = '<div class="empty-state">No persisted anomaly events.</div>';
      return;
    }
    list.replaceChildren(...items.map((event) => {
      const card = document.createElement("article");
      card.className = "event-card";

      const top = document.createElement("div");
      top.className = "event-top";
      const severity = document.createElement("span");
      severity.className = "event-severity";
      const severityDot = document.createElement("span");
      severityDot.className = "severity-dot";
      severity.append(severityDot, document.createTextNode(event.severity || "Severity unavailable"));
      const status = document.createElement("span");
      status.className = `event-status${event.status === "open" ? " status-open" : ""}`;
      status.textContent = event.status === "open" || event.status === "closed"
        ? event.status
        : "Status unavailable";
      top.append(severity, status);
      card.append(top);

      const time = document.createElement("div");
      time.className = "event-time";
      time.textContent = `Started ${formatTimestamp(event.timestamp_utc)} IST${event.last_timestamp_utc ? ` · Last seen ${formatTimestamp(event.last_timestamp_utc)} IST` : ""}`;
      card.append(time);

      const metrics = document.createElement("div");
      metrics.className = "event-metrics";
      [
        ["ACTUAL CPU", event.actual_cpu_pct, "%"],
        ["EXPECTED CPU", event.expected_cpu_pct, "%"],
        ["THRESHOLD", event.dynamic_threshold_pct, "%"],
      ].forEach(([label, value, suffix]) => {
        const metric = document.createElement("div");
        metric.className = "event-metric";
        const caption = document.createElement("small");
        caption.textContent = label;
        const number = document.createElement("strong");
        number.textContent = value === null || value === undefined
          ? "—"
          : `${formatNumber(value, 2)}${suffix}`;
        metric.append(caption, number);
        metrics.append(metric);
      });
      card.append(metrics);

      const explanation = document.createElement("p");
      explanation.className = "event-explanation";
      explanation.textContent = event.explanation || "Detector explanation unavailable.";
      card.append(explanation);

      const context = document.createElement("div");
      context.className = "event-context";
      const contextName = event.workload_context_key
        ? titleCase(event.workload_context_key)
        : "Workload context unavailable";
      const closeTime = event.closed_at_utc
        ? ` · Closed ${formatTimestamp(event.closed_at_utc)} IST`
        : "";
      context.textContent = `${contextName}${closeTime}`;
      card.append(context);
      return card;
    }));
  }

  function render15mAnalysis(items) {
    const list = byId("analysis-15m-list");
    if (items.length === 0) {
      list.innerHTML = '<div class="empty-state">No completed 15-minute analysis windows are available.</div>';
      return;
    }

    list.replaceChildren(...items.map((item) => {
      const card = document.createElement("article");
      card.className = "analysis-card";

      const header = document.createElement("div");
      header.className = "analysis-card-header";
      const heading = document.createElement("div");
      const title = document.createElement("h3");
      title.textContent = `Target ending ${formatTimestamp(item.target_end_utc)} IST`;
      const session = document.createElement("div");
      session.className = "analysis-session";
      session.textContent = `Market session: ${titleCase(item.session_label)} · Slot: ${item.slot_start_local} IST · Source: ${titleCase(item.data_origin)}`;
      heading.append(title, session);

      const metricDecisions = item.metric_decisions || {};
      const cpuDecision = metricDecisions.cpu;
      const statusValue = cpuDecision?.status || item.official_decision_status;
      const status = document.createElement("span");
      status.className = `analysis-status status-${String(statusValue).toLowerCase().replaceAll("_", "-")}`;
      status.textContent = `CPU · ${statusValue}`;
      header.append(heading, status);
      card.append(header);

      const ranges = document.createElement("div");
      ranges.className = "analysis-ranges";
      const range = document.createElement("div");
      range.className = "analysis-range";
      const caption = document.createElement("strong");
      caption.textContent = "COMPLETED TARGET · 15 MINUTES";
      const value = document.createElement("span");
      value.textContent = `${formatTimestamp(item.target_start_ist)} – ${formatTimestamp(item.target_end_ist)} IST`;
      range.append(caption, value);
      ranges.append(range);
      const historicalRange = document.createElement("div");
      historicalRange.className = "analysis-range";
      const historicalCaption = document.createElement("strong");
      historicalCaption.textContent = "HISTORICAL BASELINE · SAME SESSION AND SLOT";
      const historicalValue = document.createElement("span");
      historicalValue.textContent = `${item.baseline_bucket_count} valid buckets · ${item.baseline_search_trading_days} trading-day search · ${item.readiness_state}`;
      historicalRange.append(historicalCaption, historicalValue);
      ranges.append(historicalRange);
      card.append(ranges);

      const metrics = document.createElement("div");
      metrics.className = "analysis-metrics";
      const metricRows = [
        ["cpu", "CPU", "%", item.target_cpu_median_pct, item.baseline_cpu_median_pct],
        ["ram", "RAM", "%", item.target_ram_mean_pct, null],
        ["tps", "TPS", "tx/s", item.target_throughput_mean_tps, null],
      ];
      metricRows.forEach(([key, name, unit, fallbackTarget, fallbackBaseline]) => {
        const decision = metricDecisions[key];
        const metricStatus = decision?.status || "UNAVAILABLE";
        const target = decision?.target_median ?? fallbackTarget;
        const baseline = decision?.baseline_median ?? fallbackBaseline;
        const threshold = decision?.score_threshold;
        const scoreLabel = decision
          ? `H ${formatNumber(decision.high_score, 2)} · L ${formatNumber(decision.low_score, 2)} · threshold ${formatNumber(threshold, 2)}`
          : "Metric-specific decision unavailable";
        const readiness = decision?.readiness_state || item.readiness_state;
        const duration = decision?.consecutive_anomaly_duration_seconds || 0;
        const value = `${formatNumber(target, key === "tps" ? 0 : 2)} ${unit} · baseline ${formatNumber(baseline, key === "tps" ? 0 : 2)} ${unit}`;
        const label = `${name} · ${metricStatus} · ${readiness}`;
        const metric = document.createElement("div");
        metric.className = `analysis-metric metric-decision status-${String(metricStatus).toLowerCase().replaceAll("_", "-")}`;
        const caption = document.createElement("small");
        caption.textContent = label;
        const content = document.createElement("strong");
        content.textContent = value;
        const score = document.createElement("small");
        score.textContent = `${scoreLabel} · ${decision?.baseline_bucket_count ?? item.baseline_bucket_count} historical buckets`;
        const durationLabel = document.createElement("small");
        durationLabel.textContent = `Consecutive duration: ${duration ? `${Math.floor(duration / 60)} min` : "0 min"}`;
        metric.append(caption, content, score, durationLabel);
        metrics.append(metric);
      });
      [
        ["CPU · TARGET MEAN / MAX", `${formatNumber(item.target_cpu_mean_pct, 2)}% / ${formatNumber(item.target_cpu_max_pct, 2)}%`],
        ["TARGET COVERAGE", `${formatNumber(item.target_coverage_pct, 2)}% · ${formatNumber(item.target_sample_count, 0)} / ${formatNumber(item.target_expected_sample_count, 0)} readings`],
      ].forEach(([label, value]) => {
        const metric = document.createElement("div");
        metric.className = "analysis-metric";
        const caption = document.createElement("small");
        caption.textContent = label;
        const content = document.createElement("strong");
        content.textContent = value;
        metric.append(caption, content);
        metrics.append(metric);
      });
      card.append(metrics);

      const details = document.createElement("p");
      details.className = "analysis-details";
      details.textContent = `CPU compatibility baseline timestamps: ${item.baseline_bucket_starts_utc.map((timestamp) => formatTimestamp(timestamp)).join(", ") || "none"}. Scoring ${item.scoring_version}. Target ${item.target_contaminated ? "is contaminated/injected and excluded from future baseline learning" : "is not flagged as contaminated"}. Each metric uses its own same-slot historical median/MAD baseline and decision.`;
      card.append(details);
      const explanation = document.createElement("p");
      explanation.className = "analysis-explanation";
      const explanations = ["cpu", "ram", "tps"]
        .map((key) => metricDecisions[key] ? `${key.toUpperCase()}: ${metricDecisions[key].explanation}` : null)
        .filter(Boolean);
      explanation.textContent = explanations.length
        ? explanations.join(" ")
        : `Official CPU decision: ${item.official_decision_status}. ${item.explanation}`;
      card.append(explanation);
      return card;
    }));
  }

  function renderPhase11_16Evaluation(report) {
    const list = byId("phase11-16-evaluation");
    const modelEntries = Object.entries(report.models || {});
    if (modelEntries.length !== 2) {
      throw new Error("The evaluation report does not contain both models.");
    }
    const card = document.createElement("article");
    card.className = "analysis-card experimental-card";
    const heading = document.createElement("h3");
    heading.textContent = `${report.test_bucket_count} test buckets · ${report.sample_count} samples · ${report.evaluation_unit}`;
    card.append(heading);
    modelEntries.forEach(([name, metrics]) => {
      const row = document.createElement("p");
      row.className = "analysis-explanation";
      const matrix = metrics.confusion_matrix?.rows_actual_anomaly_normal;
      row.textContent = `${name.replaceAll("_", " ")} — Precision ${formatNumber(metrics.precision, 3)} · Recall ${formatNumber(metrics.recall, 3)} · F1 ${formatNumber(metrics.f1, 3)} · TP ${metrics.true_positives} / FP ${metrics.false_positives} / TN ${metrics.true_negatives} / FN ${metrics.false_negatives} · confusion [actual anomaly/normal × predicted anomaly/normal] ${JSON.stringify(matrix)}`;
      card.append(row);
    });
    const method = document.createElement("p");
    method.className = "analysis-explanation";
    method.textContent = `${report.dataset_type}. Train/test leakage: ${report.training_test_leakage ? "present" : "none"}. Isolation Forest training: ${report.isolation_forest_training_source}`;
    card.append(method);
    list.replaceChildren(card);
    const phaseModel = report.models.phase_11_10_adaptive_detector;
    const forest = report.models.isolation_forest;
    const comparison = byId("phase11-16-evaluation-label");
    comparison.textContent = phaseModel.f1 === forest.f1
      ? "Measured F1 is tied; this fixture does not establish a winner."
      : `Measured on this labelled fixture only: ${phaseModel.f1 > forest.f1 ? "Phase 11.10" : "Isolation Forest"} has higher F1 by ${formatNumber(Math.abs(phaseModel.f1 - forest.f1), 3)}. Not production validation.`;
  }

  async function loadPhase11_16Evaluation(signal) {
    const error = byId("phase11-16-evaluation-error");
    try {
      const report = await fetchJson("/api/experimental/evaluation", signal);
      renderPhase11_16Evaluation(report);
      error.hidden = true;
    } catch (requestError) {
      if (requestError.name === "AbortError") return;
      error.textContent = `Unable to load labelled demo evaluation: ${requestError.message}`;
      error.hidden = false;
    }
  }

  function renderEarlyWarnings(items) {
    const list = byId("early-warning-list");
    const warnings = items.filter((item) => item.status === "EARLY_WARNING");
    if (warnings.length === 0) {
      list.innerHTML = '<div class="empty-state">No supported five-minute early warnings.</div>';
      return;
    }
    list.replaceChildren(...warnings.map((item) => {
      const card = document.createElement("article");
      card.className = "analysis-card";
      const heading = document.createElement("h3");
      heading.textContent = `${item.metric.toUpperCase()} · EARLY_WARNING`;
      const details = document.createElement("p");
      details.className = "analysis-explanation";
      details.textContent = `${formatTimestamp(item.window_start_utc)} – ${formatTimestamp(item.window_end_utc)} IST · ${item.session_phase} · score ${formatNumber(item.score, 2)} / threshold ${formatNumber(item.score_threshold, 2)} · ${item.sample_count} samples (${formatNumber(item.coverage_pct, 1)}% coverage)${item.drift_confirmed ? " · drift confirmed" : ""}`;
      card.append(heading, details);
      return card;
    }));
  }

  async function loadEarlyWarnings(signal) {
    const earlyWarningError = byId("early-warning-error");
    try {
      const earlyWarnings = await fetchJson("/api/telemetry/early-warnings?limit=100", signal);
      if (!Array.isArray(earlyWarnings.items)) {
        throw new Error("The API returned an unexpected early-warning response.");
      }
      renderEarlyWarnings(earlyWarnings.items);
      earlyWarningError.hidden = true;
    } catch (requestError) {
      if (requestError.name === "AbortError") return;
      earlyWarningError.textContent = `Unable to load early warnings: ${requestError.message}`;
      earlyWarningError.hidden = false;
    }
  }

  function renderInjection(state) {
    currentInjectionId = state?.injection_id || null;
    const status = state?.status || "unavailable";
    const stateLabel = {
      idle: "Ready",
      pending: "Queued for worker",
      active: "Injection active",
      completed: "Injection completed",
      stopped: "Injection stopped",
      expired: "Expired before worker start",
      failed: "Injection failed",
    }[status] || "Status unavailable";
    byId("injection-state").textContent = injectionRequestUiState?.label || stateLabel;
    const sampleRange = state?.first_sample_utc
      ? ` · samples ${formatTimestamp(state.first_sample_utc)}–${formatTimestamp(state.last_sample_utc)} IST`
      : "";
    const startedAt = state?.started_at_utc ? new Date(state.started_at_utc).getTime() : NaN;
    const lastSampleAt = state?.last_sample_utc ? new Date(state.last_sample_utc).getTime() : NaN;
    let elapsed = Number.isFinite(startedAt) && Number.isFinite(lastSampleAt)
      ? Math.max(0, Math.floor((lastSampleAt - startedAt) / 1000))
      : null;
    if (elapsed !== null && ["completed", "stopped", "expired"].includes(status)) {
      elapsed = Math.min(elapsed, Number(state.duration_seconds) || elapsed);
    }
    const detail = state?.injection_id
      ? `${Object.entries(state.metric_targets || {}).map(([metric, effect]) => `${metric.toUpperCase()} ${effect.direction} → ${formatNumber(effect.target_value, metric === "tps" ? 0 : 1)}${metric === "tps" ? " TPS" : "%"}`).join(" · ")} · ${state.duration_seconds ?? "—"} simulated seconds · ${elapsed === null ? "elapsed unavailable" : `${elapsed}s elapsed`} · ${state.samples_injected ?? 0} persisted samples · ID ${state.injection_id}${sampleRange}`
      : status === "idle"
        ? "Control is limited to this computer."
        : "Start or restart the worker to enable demo control.";
    const scheduled = state?.scheduled_start_utc
      ? ` · scheduled ${formatTimestamp(state.scheduled_start_utc)} IST`
      : "";
    byId("injection-status-detail").textContent = injectionRequestUiState?.detail || `${detail}${scheduled}`;
    const dot = byId("injection-state-dot");
    dot.className = `injection-state-dot${status === "active" || status === "pending" ? " is-active" : status === "completed" || status === "stopped" ? " is-complete" : ""}`;
    injectionStartButton.disabled = injectionRequestInProgress || status === "active" || status === "pending";
    injectionStopButton.disabled = injectionRequestInProgress || (status !== "active" && status !== "pending");
  }

  async function refreshInjectionStatus() {
    if (statusRequestInProgress || injectionRequestInProgress || pageDisposed) return;
    statusRequestInProgress = true;
    try {
      const state = await fetchJson("/api/demo/metric-injection", undefined);
      renderInjection(state);
      if (injectionError.textContent.startsWith("Demo control unavailable:")) {
        injectionError.hidden = true;
      }
    } catch (error) {
      renderInjection({ status: "unavailable" });
      injectionError.textContent = `Demo control unavailable: ${error.message}`;
      injectionError.hidden = false;
    } finally {
      statusRequestInProgress = false;
    }
  }

  function monitorStat(label, value) {
    const card = document.createElement("div");
    card.className = "monitor-stat";
    const caption = document.createElement("span");
    caption.textContent = label;
    const content = document.createElement("strong");
    content.textContent = value == null || value === "" ? "—" : String(value);
    card.append(caption, content);
    return card;
  }

  function monitorModelCard(title, state, details) {
    const card = document.createElement("article");
    card.className = "monitor-model-card";
    const heading = document.createElement("h3");
    heading.textContent = title;
    const status = document.createElement("p");
    status.className = `monitor-state is-${state.kind}`;
    status.textContent = state.label;
    card.append(heading, status);
    details.forEach((detail) => {
      const line = document.createElement("p");
      line.textContent = detail;
      card.append(line);
    });
    return card;
  }

  function monitorDecisionState(status, readiness) {
    const value = String(status || "").toUpperCase();
    const ready = !readiness || readiness === "BASELINE_READY";
    if (value === "HIGH_ANOMALY" || value === "LOW_ANOMALY") {
      return { kind: "anomaly", label: "ANOMALY DETECTED" };
    }
    if (value.includes("ERROR") || value.includes("UNAVAILABLE") || value.includes("UNSUPPORTED") || value.includes("FAILED")) {
      return { kind: "warning", label: "ERROR / UNAVAILABLE" };
    }
    if (!ready || value.includes("INSUFFICIENT") || value.includes("BASELINE_UNAVAILABLE")) {
      return { kind: "warning", label: "INSUFFICIENT DATA" };
    }
    if (value === "NORMAL" || value === "NO_ANOMALY_DETECTED") {
      return { kind: "normal", label: "NO ANOMALY DETECTED" };
    }
    return { kind: "pending", label: "PENDING EVALUATION" };
  }

  function combinedMonitorState(outcomes) {
    if (outcomes.some((outcome) => outcome.kind === "anomaly")) {
      return { kind: "anomaly", label: "ANOMALY DETECTED" };
    }
    if (outcomes.length && outcomes.every((outcome) => outcome.kind === "normal")) {
      return { kind: "normal", label: "NO ANOMALY DETECTED" };
    }
    if (outcomes.some((outcome) => outcome.kind === "warning")) {
      return {
        kind: "warning",
        label: outcomes.some((outcome) => outcome.label === "ERROR / UNAVAILABLE")
          ? "ERROR / UNAVAILABLE"
          : "INSUFFICIENT DATA",
      };
    }
    return { kind: "pending", label: "PENDING EVALUATION" };
  }

  function setMonitorDetection(state, detail) {
    const banner = byId("monitor-detection-status");
    banner.className = `monitor-detection-status is-${state.kind}`;
    byId("monitor-detection-label").textContent = state.label;
    byId("monitor-detection-detail").textContent = detail;
  }

  function formatMonitorTimestamp(value) {
    return value ? `${formatTimestamp(value)} IST` : "not recorded";
  }

  function renderInjectionMonitor(monitor) {
    currentInjectionMonitor = monitor?.injection_id ? monitor : null;
    const lifecycle = byId("monitor-lifecycle");
    const summary = byId("monitor-summary");
    const telemetry = byId("monitor-telemetry");
    const models = byId("monitor-models");
    const events = byId("monitor-events");
    if (!currentInjectionMonitor) {
      lifecycle.className = "analysis-status status-pending-configuration";
      lifecycle.textContent = "NO INJECTION";
      summary.innerHTML = '<div class="empty-state">No persisted metric injection is available. Start one using the controls above.</div>';
      telemetry.replaceChildren();
      models.replaceChildren();
      events.innerHTML = '<div class="empty-state">No injection-scoped detector decisions yet.</div>';
      setMonitorDetection(
        { kind: "pending", label: "PENDING EVALUATION" },
        "Waiting for a persisted injection and its detector results.",
      );
      renderCharts(currentSamples, null);
      return;
    }

    const data = currentInjectionMonitor;
    lifecycle.className = `analysis-status status-${String(data.lifecycle || "ERROR").toLowerCase()}`;
    lifecycle.textContent = data.lifecycle || "ERROR";
    const targetText = Object.entries(data.metric_targets || {})
      .map(([metric, target]) => `${metric.toUpperCase()} ${target.direction} → ${formatNumber(target.target_value, metric === "tps" ? 0 : 1)}${metric === "tps" ? " TPS" : "%"}`)
      .join(" · ") || "target unavailable";
    const endTime = data.ended_at_utc || data.expected_end_utc;
    const buckets = data.buckets || [];
    const normalSamples = buckets.reduce((total, bucket) => total + (bucket.normal_sample_count || 0), 0);
    const summaryItems = [
      monitorStat("Injection ID", data.injection_id),
      monitorStat("Metric / target", targetText),
      monitorStat("Start time", formatMonitorTimestamp(data.started_at_utc || data.scheduled_start_utc)),
      monitorStat("End time", formatMonitorTimestamp(endTime)),
      monitorStat("Duration / elapsed / observing", `${data.duration_seconds ?? "—"}s / ${formatNumber(data.elapsed_simulated_seconds, 1)}s / ${formatNumber(data.observation_elapsed_simulated_seconds, 1)}s simulated`),
      monitorStat("Injected samples", `${data.observed_injected_sample_count} observed / ${data.persisted_injected_sample_count} recorded`),
      monitorStat("Normal samples in linked buckets", normalSamples),
      monitorStat("Worker / latest telemetry", `${data.worker_status || "UNKNOWN"} · ${formatMonitorTimestamp(data.latest_sample?.timestamp_utc)}`),
    ];
    summary.replaceChildren(...summaryItems);

    const latest = data.latest_sample;
    telemetry.replaceChildren(...[
      monitorStat("Live CPU", latest ? `${formatNumber(latest.cpu_utilization_pct, 2)}%` : "missing"),
      monitorStat("Live RAM", latest ? `${formatNumber(latest.ram_utilization_pct, 2)}%` : "missing"),
      monitorStat("Live TPS", latest ? formatNumber(latest.transaction_throughput_tps, 0) : "missing"),
      monitorStat("Latest telemetry timestamp", formatMonitorTimestamp(latest?.timestamp_utc)),
    ]);

    const p18 = data.phase11_18 || {};
    const targetMetrics = Object.keys(data.metric_targets || {});
    const phase18Outcomes = targetMetrics.map((metric) => {
      const result = p18.metrics?.[metric];
      const decision = result?.decision;
      const exactDecision = decision?.injection_id === data.injection_id;
      let state = exactDecision
        ? monitorDecisionState(decision.status, decision.readiness_state)
        : monitorDecisionState(result?.status || p18.status, decision?.readiness_state);
      if (!exactDecision && (state.kind === "anomaly" || state.kind === "normal")) {
        state = monitorDecisionState("WAITING_FOR_EVALUATION");
      }
      return {
        metric,
        state,
        decision: exactDecision ? decision : null,
        detail: exactDecision
          ? `${metric.toUpperCase()}: ${state.label} · ${decision.status} · score ${formatNumber(decision.score, 3)} / threshold ${formatNumber(decision.threshold, 3)} · evaluated ${formatMonitorTimestamp(decision.evaluation_timestamp_utc)} · window ${formatMonitorTimestamp(decision.window_start_utc)} – ${formatMonitorTimestamp(decision.window_end_utc)} · injection ${decision.injection_id}`
          : `${metric.toUpperCase()}: ${state.label} · no exact-ID Phase 11.18 decision`,
      };
    });

    const phase18AnomalyDetected = p18.has_anomaly === true
      || (p18.has_anomaly == null && (p18.decisions || []).some((decision) => (
        decision.injection_id === data.injection_id
        && (decision.status === "HIGH_ANOMALY" || decision.status === "LOW_ANOMALY")
      )));
    const phase18SummaryState = phase18AnomalyDetected
      ? { kind: "anomaly", label: "ANOMALY DETECTED" }
      : combinedMonitorState(phase18Outcomes.map((outcome) => outcome.state));
    const phase18LatestDetails = targetMetrics.map((metric) => {
      const latestStatus = p18.latest_status_by_metric?.[metric];
      const latestDecision = p18.metrics?.[metric]?.decision;
      const status = latestStatus?.status || latestDecision?.status;
      const evaluationTime = latestStatus?.evaluation_timestamp_utc
        || latestDecision?.evaluation_timestamp_utc;
      return status
        ? `${metric.toUpperCase()} latest status: ${status} · evaluated ${formatMonitorTimestamp(evaluationTime)}`
        : `${metric.toUpperCase()} latest status: no linked decision`;
    });

    const bucketOutcomes = (key) => (
      key === "isolation_forest" ? ["combined"] : targetMetrics
    ).map((metricKey) => {
      const combined = metricKey === "combined";
      const metric = combined ? "combined_cpu_ram_tps" : metricKey;
      const metricLabel = combined ? "COMBINED CPU/RAM/TPS" : metric.toUpperCase();
      const latestBucket = buckets[buckets.length - 1];
      if (!latestBucket) {
        const state = monitorDecisionState(
          data.phase11_18?.status === "UNSUPPORTED_SESSION" ? "UNSUPPORTED_SESSION" : "WAITING_FOR_BUCKET",
        );
        return { metric, state, detail: `${metricLabel}: ${state.label} · no injection bucket is available` };
      }
      if (latestBucket.bucket_state === "UNSUPPORTED_SESSION") {
        const state = monitorDecisionState("UNSUPPORTED_SESSION");
        return { metric, state, detail: `${metricLabel}: ${state.label} · unsupported market session` };
      }
      if (latestBucket.bucket_state !== "EVALUATED") {
        const state = monitorDecisionState("WAITING_FOR_BUCKET");
        const bucketEnd = formatMonitorTimestamp(latestBucket.bucket_end_utc);
        const detail = latestBucket.bucket_state === "WAITING_FOR_PROCESSING"
          ? "bucket complete; waiting for detector processing"
          : `bucket not complete; ends ${bucketEnd}`;
        return { metric, state, detail: `${metricLabel}: ${state.label} · ${detail}` };
      }
      if (latestBucket.injection_id !== data.injection_id) {
        const state = monitorDecisionState("UNAVAILABLE");
        return { metric, state, detail: `${metricLabel}: ${state.label} · bucket injection ID does not match` };
      }
      const result = combined
        ? latestBucket.combined_detectors?.isolation_forest
          || latestBucket.metrics?.cpu?.isolation_forest
        : latestBucket.metrics?.[metric]?.[key];
      if (!result || result.injection_id !== data.injection_id) {
        const state = monitorDecisionState("UNAVAILABLE");
        return { metric, state, detail: `${metricLabel}: ${state.label} · no exact-ID result in the completed bucket` };
      }
      const state = monitorDecisionState(result.status, result.readiness_state);
      return {
        metric,
        state,
        result,
        detail: `${metricLabel}: ${state.label} · ${result.status} · score ${formatNumber(result.score, 3)}${result.threshold == null ? "" : ` / threshold ${formatNumber(result.threshold, 3)}`} · bucket-level result at ${formatMonitorTimestamp(result.result_timestamp_utc || result.window_end_utc)} · processed ${formatMonitorTimestamp(result.processing_timestamp_utc || result.detection_timestamp_utc)} · injection ${result.injection_id}`,
      };
    });

    const detectorDefinitions = [
      {
        key: "phase11_18",
        title: "Phase 11.18 · rolling 60s / stride 15s",
        outcomes: phase18Outcomes,
        state: phase18SummaryState,
        details: [
          phase18AnomalyDetected
            ? "Anomaly detected in at least one stored Phase 11.18 decision linked to this injection."
            : "No stored Phase 11.18 decision linked to this injection is HIGH or LOW.",
          ...phase18LatestDetails,
          ...phase18Outcomes.map((outcome) => outcome.detail),
        ],
      },
      {
        key: "phase11_10",
        title: "Phase 11.10 · completed 15-minute bucket",
        outcomes: bucketOutcomes("phase11_10"),
      },
      {
        key: "isolation_forest",
        title: "Isolation Forest · combined CPU/RAM/TPS · completed 15-minute bucket",
        outcomes: bucketOutcomes("isolation_forest"),
      },
    ];
    detectorDefinitions.slice(1).forEach((detector) => {
      detector.details = detector.outcomes.map((outcome) => outcome.detail);
      buckets.forEach((bucket) => {
        if (bucket === buckets[buckets.length - 1] || bucket.bucket_state !== "EVALUATED") return;
        if (detector.key === "isolation_forest") {
          const result = bucket.combined_detectors?.isolation_forest
            || bucket.metrics?.cpu?.isolation_forest;
          if (result?.injection_id === data.injection_id) {
            const state = monitorDecisionState(result.status, result.readiness_state);
            detector.details.push(
              `COMBINED CPU/RAM/TPS · earlier bucket ${formatMonitorTimestamp(bucket.bucket_start_utc)}: ${state.label} · ${result.status} · score ${formatNumber(result.score, 3)} · bucket-level result at ${formatMonitorTimestamp(result.result_timestamp_utc || result.window_end_utc)} · processed ${formatMonitorTimestamp(result.processing_timestamp_utc || result.detection_timestamp_utc)} · injection ${result.injection_id}`,
            );
          }
          return;
        }
        targetMetrics.forEach((metric) => {
          const result = bucket.metrics?.[metric]?.[detector.key];
          if (result?.injection_id === data.injection_id) {
            const state = monitorDecisionState(result.status, result.readiness_state);
            detector.details.push(
              `${metric.toUpperCase()} · earlier bucket ${formatMonitorTimestamp(bucket.bucket_start_utc)}: ${state.label} · ${result.status} · score ${formatNumber(result.score, 3)}${result.threshold == null ? "" : ` / threshold ${formatNumber(result.threshold, 3)}`} · bucket-level result at ${formatMonitorTimestamp(result.result_timestamp_utc || result.window_end_utc)} · processed ${formatMonitorTimestamp(result.processing_timestamp_utc || result.detection_timestamp_utc)} · injection ${result.injection_id}`,
            );
          }
        });
      });
    });
    const detectorStates = detectorDefinitions.map((detector) => ({
      name: detector.key === "phase11_18" ? "Phase 11.18" : detector.key === "phase11_10" ? "Phase 11.10" : "Isolation Forest",
      ...(detector.state || combinedMonitorState(detector.outcomes.map((outcome) => outcome.state))),
    }));
    detectorDefinitions.forEach((detector, index) => {
      const state = detector.state || combinedMonitorState(detector.outcomes.map((outcome) => outcome.state));
      detectorDefinitions[index].state = state;
    });
    const errors = data.errors || [];
    const overall = combinedMonitorState(detectorStates);
    if (errors.length && overall.kind !== "anomaly") {
      overall.kind = "warning";
      overall.label = "ERROR / UNAVAILABLE";
    }
    setMonitorDetection(
      overall,
      `${detectorStates.map((detector) => `${detector.name}: ${detector.label}`).join(" · ")}${errors.length ? ` · ${errors.join(" · ")}` : ""}`,
    );
    models.replaceChildren(...detectorDefinitions.map((detector) => monitorModelCard(
      detector.title,
      detector.state,
      detector.details,
    )));

    const feed = [];
    (p18.decisions || []).forEach((decision) => {
      feed.push({
        timestamp: decision.evaluation_timestamp_utc,
        model: "PHASE 11.18",
        metric: decision.metric,
        status: decision.status,
        score: decision.score,
        threshold: decision.threshold,
        injectionId: decision.injection_id,
        window: `${decision.window_start_utc} – ${decision.window_end_utc}`,
      });
    });
    buckets.filter((bucket) => bucket.bucket_state === "EVALUATED").forEach((bucket) => {
      Object.entries(bucket.metrics || {}).forEach(([metric, decisions]) => {
        const result = decisions.phase11_10;
        if (result) feed.push({
          timestamp: result.result_timestamp_utc || result.window_end_utc,
          processingTimestamp: result.processing_timestamp_utc
            || result.detection_timestamp_utc,
          granularity: "bucket-level",
          model: result.model,
          metric,
          status: result.status,
          score: result.score,
          threshold: result.threshold,
          injectionId: result.injection_id,
          window: `${result.window_start_utc} – ${result.window_end_utc}`,
        });
      });
      const combinedResult = bucket.combined_detectors?.isolation_forest
        || bucket.metrics?.cpu?.isolation_forest;
      if (combinedResult) feed.push({
        timestamp: combinedResult.result_timestamp_utc
          || combinedResult.window_end_utc
          || bucket.bucket_end_utc,
        processingTimestamp: combinedResult.processing_timestamp_utc
          || combinedResult.detection_timestamp_utc,
        granularity: "bucket-level",
        model: "ISOLATION FOREST",
        metric: "COMBINED CPU/RAM/TPS",
        status: combinedResult.status,
        score: combinedResult.score,
        threshold: combinedResult.threshold,
        injectionId: combinedResult.injection_id,
        window: `${combinedResult.window_start_utc || bucket.bucket_start_utc} – ${combinedResult.window_end_utc || bucket.bucket_end_utc}`,
      });
    });
    feed.sort((left, right) => String(right.timestamp).localeCompare(String(left.timestamp)));
    if (!feed.length) {
      events.innerHTML = '<div class="empty-state">No detector decisions linked to this injection ID yet. Missing results are not treated as NORMAL.</div>';
    } else {
      events.replaceChildren(...feed.slice(0, 100).map((event) => {
        const row = document.createElement("p");
        const anomaly = event.status === "HIGH_ANOMALY" || event.status === "LOW_ANOMALY";
        row.className = `monitor-event${anomaly ? " is-anomaly" : ""}`;
        const resultTiming = event.granularity === "bucket-level"
          ? ` · bucket-level result · processed ${formatMonitorTimestamp(event.processingTimestamp)}`
          : "";
        row.textContent = `${formatMonitorTimestamp(event.timestamp)} · ${event.model} · ${event.metric.toUpperCase()} · ${event.status} · score ${event.score == null ? "unavailable" : formatNumber(event.score, 3)}${event.threshold == null ? "" : ` / threshold ${formatNumber(event.threshold, 3)}`}${resultTiming} · injection ${event.injectionId || data.injection_id} · window ${event.window}`;
        return row;
      }));
    }
    const historical = byId("monitor-historical");
    historical.innerHTML = '<div class="empty-state">Historical detections are not included in this injection’s results. See the separate persisted anomaly event feed below.</div>';
    byId("monitor-error").hidden = !(data.errors || []).length;
    if (data.errors?.length) byId("monitor-error").textContent = data.errors.join(" · ");
    renderCharts(currentSamples, data);
  }

  async function loadInjectionMonitor(signal) {
    if (monitorRequestInProgress || pageDisposed || injectionRequestInProgress || !currentInjectionId) return;
    monitorRequestInProgress = true;
    const requestGeneration = injectionMonitorGeneration;
    try {
      const response = await fetchJson("/api/demo/metric-injection/monitor", signal);
      if (requestGeneration !== injectionMonitorGeneration) return;
      renderInjectionMonitor(response);
      byId("monitor-error").hidden = !(response.errors || []).length;
      if (response.errors?.length) byId("monitor-error").textContent = response.errors.join(" · ");
    } catch (error) {
      if (error.name === "AbortError") return;
      if (requestGeneration !== injectionMonitorGeneration) return;
      currentInjectionMonitor = null;
      if (error.message.includes("404") || error.message.includes("No persisted metric injection")) {
        renderInjectionMonitor(null);
        byId("monitor-error").hidden = true;
      } else {
        byId("monitor-error").textContent = `Injection monitor unavailable: ${error.message}`;
        byId("monitor-error").hidden = false;
        renderInjectionMonitor(null);
        setMonitorDetection(
          { kind: "warning", label: "ERROR / UNAVAILABLE" },
          `Injection monitor unavailable: ${error.message}`,
        );
      }
    } finally {
      monitorRequestInProgress = false;
    }
  }

  async function sendInjectionCommand(method, payload = undefined) {
    if (injectionRequestInProgress) return;
    injectionRequestInProgress = true;
    injectionStartButton.disabled = true;
    injectionStopButton.disabled = true;
    injectionError.hidden = true;
    injectionRequestUiState = {
      label: method === "POST" ? "SUBMITTING" : "STOPPING",
      detail: method === "POST"
        ? `Submitting ${Object.entries(payload?.metric_targets || {}).map(([metric, target]) => `${metric.toUpperCase()} ${target.direction} → ${formatNumber(target.target_value, metric === "tps" ? 0 : 1)}${metric === "tps" ? " TPS" : "%"}`).join(" · ")} for ${payload?.duration_seconds ?? "—"} simulated seconds. Awaiting API confirmation.`
        : "Stop request sent. The injection remains active until the API confirms its state.",
    };
    if (method === "POST") {
      injectionMonitorGeneration += 1;
      window.clearTimeout(monitorRefreshTimer);
      renderInjectionMonitor(null);
    }
    renderInjection({ status: method === "POST" ? "submitting" : "stopping" });
    try {
      const response = await fetchWithTimeout("/api/demo/metric-injection", {
        method,
        headers: payload
          ? { Accept: "application/json", "Content-Type": "application/json" }
          : { Accept: "application/json" },
        body: payload ? JSON.stringify(payload) : undefined,
      });
      const result = await response.json();
      if (!response.ok) {
        throw new Error(typeof result.detail === "string" ? result.detail : `Request failed (${response.status})`);
      }
      injectionRequestUiState = null;
      renderInjection(result);
      await loadInjectionMonitor();
    } catch (error) {
      injectionRequestUiState = null;
      injectionError.textContent = `Demo request failed: ${error.message}`;
      injectionError.hidden = false;
      await refreshInjectionStatus();
    } finally {
      injectionRequestInProgress = false;
      await refreshInjectionStatus();
      await loadInjectionMonitor();
    }
  }

  function updateFreshness() {
    const sampleTime = latestSampleTimestamp ? new Date(latestSampleTimestamp).getTime() : NaN;
    const advancedAge = lastSampleAdvancedAt === null
      ? Infinity
      : Math.max(0, Date.now() - lastSampleAdvancedAt);
    const persistedAge = Number.isFinite(sampleTime)
      ? Math.max(0, Date.now() - sampleTime)
      : Infinity;
    const age = simulationSpeed > 1 ? advancedAge : persistedAge;
    const ageSeconds = Number.isFinite(age) ? Math.floor(age / 1000) : null;
    const disconnected = telemetryDisconnected || !latestSampleTimestamp;
    const stale = !disconnected && age > STALE_AFTER_MS;
    const ageLabel = ageSeconds === null
      ? "age unavailable"
      : simulationSpeed > 1
        ? `stream advanced ${ageSeconds}s ago`
        : `sample age ${ageSeconds}s`;
    byId("updated-at").textContent = latestSampleTimestamp
      ? `Persisted sample ${formatTimestamp(latestSampleTimestamp)} IST · ${ageLabel}`
      : "No persisted telemetry sample available";
    staleNotice.hidden = !disconnected && !stale;
    if (disconnected) {
      staleNotice.textContent = latestSampleTimestamp
        ? `DISCONNECTED — latest persisted sample ${formatTimestamp(latestSampleTimestamp)} IST · ${ageLabel}. Reconnecting…`
        : "DISCONNECTED — no persisted telemetry sample is available. Reconnecting…";
      setStatus("error", "DISCONNECTED");
    } else if (stale) {
      staleNotice.textContent = `STALE — latest persisted sample ${formatTimestamp(latestSampleTimestamp)} IST · ${ageLabel}.`;
      setStatus("stale", `STALE · ${ageLabel}`);
    } else {
      setStatus("live", `LIVE · ${ageLabel}`);
    }
  }

  async function fetchWithTimeout(url, options = {}) {
    const controller = new AbortController();
    const parentSignal = options.signal;
    let timedOut = false;
    const abortFromParent = () => controller.abort();
    if (parentSignal?.aborted) controller.abort();
    else parentSignal?.addEventListener("abort", abortFromParent, { once: true });
    const timeout = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, REQUEST_TIMEOUT_MS);
    try {
      return await fetch(url, { ...options, signal: controller.signal });
    } catch (error) {
      if (timedOut) throw new Error("Request timed out.");
      throw error;
    } finally {
      window.clearTimeout(timeout);
      parentSignal?.removeEventListener("abort", abortFromParent);
    }
  }

  async function fetchJson(url, signal) {
    const response = await fetchWithTimeout(url, {
      signal,
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      let detail = `Request failed (${response.status})`;
      try {
        const body = await response.json();
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        // Use the HTTP status when the server response is not JSON.
      }
      throw new Error(detail);
    }
    return response.json();
  }

  async function refresh() {
    if (refreshInProgress || document.hidden || pageDisposed) return;
    refreshInProgress = true;
    activeController = new AbortController();
    try {
      const [events, health] = await Promise.all([
        fetchJson(`/api/anomaly-events?limit=${EVENT_LIMIT}`, activeController.signal),
        fetchJson("/api/health", activeController.signal),
      ]);
      if (!Array.isArray(events.items)) {
        throw new Error("The API returned an unexpected response shape.");
      }
      if (![
        "REAL-TIME",
        "ACCELERATED SIMULATION",
        "DISPOSABLE TEST FIXTURE",
      ].includes(health.mode)) {
        throw new Error("The API returned an unexpected telemetry mode.");
      }
      byId("run-mode").textContent = health.mode === "REAL-TIME"
        ? "REAL-TIME"
        : health.mode === "DISPOSABLE TEST FIXTURE"
          ? "DISPOSABLE TEST FIXTURE · NOT LIVE TELEMETRY"
          : `ACCELERATED SIMULATION · ${health.simulation_speed}x`;
      simulationSpeed = health.mode === "ACCELERATED SIMULATION"
        ? Number(health.simulation_speed) || 1
        : 1;
      if (!telemetryDisconnected) errorNotice.hidden = true;
      renderEvents(events.items);
      await loadAnomalyGraphs(activeController.signal);
      await loadEarlyWarnings(activeController.signal);
      await loadPhase11_16Evaluation(activeController.signal);
    } catch (error) {
      if (error.name !== "AbortError") {
        errorNotice.textContent = `Unable to refresh dashboard data: ${error.message}. Previously displayed records are retained and may be stale.`;
        errorNotice.hidden = false;
      }
    } finally {
      refreshInProgress = false;
      activeController = null;
      scheduleRefresh();
    }
  }

  async function pollLiveData() {
    if (liveRefreshInProgress || document.hidden || pageDisposed) return;
    liveRefreshInProgress = true;
    liveController = new AbortController();
    try {
      const telemetry = await fetchJson(
        `/api/telemetry?limit=${TELEMETRY_LIMIT}`,
        liveController.signal,
      );
      if (!Array.isArray(telemetry.items)) {
        throw new Error("The telemetry API returned an unexpected response shape.");
      }
      renderTelemetry(telemetry.items);
      if (errorNotice.textContent.startsWith("Telemetry disconnected:")) {
        errorNotice.hidden = true;
      }
      await refreshInjectionStatus();
      if (currentInjectionId) {
        await loadInjectionMonitor(liveController.signal);
      } else {
        renderInjectionMonitor(null);
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        telemetryDisconnected = true;
        errorNotice.textContent = `Telemetry disconnected: ${error.message}. Retaining the last persisted sample while reconnecting.`;
        errorNotice.hidden = false;
        updateFreshness();
      }
    } finally {
      liveController = null;
      liveRefreshInProgress = false;
      if (!document.hidden && !pageDisposed) {
        window.clearTimeout(liveRefreshTimer);
        liveRefreshTimer = window.setTimeout(pollLiveData, LIVE_REFRESH_MS);
      }
    }
  }

  function scheduleRefresh() {
    window.clearTimeout(refreshTimer);
    if (!document.hidden && !pageDisposed) {
      refreshTimer = window.setTimeout(refresh, REFRESH_MS);
    }
  }

  byId("refresh-button").addEventListener("click", () => {
    window.clearTimeout(refreshTimer);
    window.clearTimeout(liveRefreshTimer);
    window.clearTimeout(monitorRefreshTimer);
    refresh();
    pollLiveData();
    loadHistory();
  });
  byId("history-days").addEventListener("change", loadHistory);
  byId("anomaly-graphs-range").addEventListener("change", () => {
    loadAnomalyGraphs(undefined, true);
  });
  injectionForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const metricTargets = {};
    ["cpu", "ram", "tps"].forEach((metric) => {
      if (!byId(`injection-${metric}-enabled`).checked) return;
      metricTargets[metric] = {
        direction: byId(`injection-${metric}-direction`).value,
        target_value: Number(byId(`injection-${metric}-target`).value),
      };
    });
    const localStart = byId("injection-start-time").value;
    if (Object.keys(metricTargets).length === 0) {
      injectionError.textContent = "Select at least one metric to inject.";
      injectionError.hidden = false;
      return;
    }
    sendInjectionCommand("POST", {
      duration_seconds: Number(byId("injection-duration").value),
      metric_targets: metricTargets,
      scheduled_start_utc: localStart ? new Date(localStart).toISOString() : null,
    });
  });
  injectionStopButton.addEventListener("click", () => {
    sendInjectionCommand("DELETE");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      window.clearTimeout(refreshTimer);
      window.clearTimeout(liveRefreshTimer);
      window.clearTimeout(monitorRefreshTimer);
      activeController?.abort();
      liveController?.abort();
    } else {
      refresh();
      pollLiveData();
      loadHistory();
    }
  });
  window.addEventListener("pagehide", () => {
    pageDisposed = true;
    window.clearTimeout(refreshTimer);
    window.clearTimeout(liveRefreshTimer);
    window.clearTimeout(monitorRefreshTimer);
    window.clearInterval(freshnessTimer);
    window.clearTimeout(monitorRefreshTimer);
    activeController?.abort();
    liveController?.abort();
    historyController?.abort();
  });
  window.addEventListener("resize", () => {
    renderCharts(currentSamples);
    if (currentHistory) drawHistoryChart(currentHistory.daily_series);
  });
  freshnessTimer = window.setInterval(updateFreshness, 1000);
  loadHistory();
  pollLiveData();
  refresh();
})();
