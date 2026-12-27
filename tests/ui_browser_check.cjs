// Browser QA uses a localhost fixture and emulated XR input; no G01 address is used.
const { spawn } = require("node:child_process");
const { mkdir } = require("node:fs/promises");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const root = path.resolve(__dirname, ".."),
    output = path.join(root, "local", "ui-qa");
  await mkdir(output, { recursive: true });
  const server = spawn(process.env.UI_PYTHON || "python", ["-B", "tests/ui_preview_server.py"], {
    cwd: root,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stderr = "";
  server.stderr.on("data", (b) => (stderr += b));
  let browser;
  try {
    const url = await new Promise((resolve, reject) => {
      let text = "";
      const timer = setTimeout(() => reject(Error("fixture did not start: " + stderr)), 15000);
      server.stdout.on("data", (b) => {
        text += b;
        const hit = text.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (hit) {
          clearTimeout(timer);
          resolve(hit[0]);
        }
      });
      server.once("exit", (code) => {
        clearTimeout(timer);
        reject(Error("fixture exited " + code + ": " + stderr));
      });
    });
    browser = await chromium.launch({
      channel: process.env.UI_BROWSER_CHANNEL || undefined,
      headless: true,
      args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
    });
    const context = await browser.newContext({
      viewport: { width: 1280, height: 900 },
      deviceScaleFactor: 1,
    });
    await context.addInitScript(() => {
      WebGLRenderingContext.prototype.makeXRCompatible = async () => {};
      const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
      const translation = (p) => {
        const m = [...identity];
        m[12] = p[0];
        m[13] = p[1];
        m[14] = p[2];
        return m;
      };
      const pose = (p, q = [0, 0, 0, 1]) => ({
        emulatedPosition: false,
        transform: {
          position: { x: p[0], y: p[1], z: p[2] },
          orientation: { x: q[0], y: q[1], z: q[2], w: q[3] },
          matrix: translation(p),
        },
      });
      const controls = {
        left: {
          p: [-0.34, 1.4, -0.7],
          q: [0, -Math.sin(0.3), 0, Math.cos(0.3)],
          buttons: [0.2, 0, 0, 0, 0, 0],
          axes: [0, 0, 0.1, -0.2],
        },
        right: {
          p: [0.34, 1.4, -0.7],
          q: [0, 0, Math.sin(0.3), Math.cos(0.3)],
          buttons: [0.4, 0, 0, 0, 0, 0],
          axes: [0, 0, -0.3, 0.4],
        },
      };
      const listeners = {},
        referenceListeners = {};
      let callback = null;
      const sources = ["left", "right"].map((side) => ({
        handedness: side,
        gripSpace: side,
        targetRaySpace: side + "-ray",
        profiles: ["oculus-touch-v3"],
        get gamepad() {
          return {
            mapping: "xr-standard",
            buttons: controls[side].buttons.map((value) => ({ value })),
            axes: controls[side].axes,
          };
        },
      }));
      const projection = () => {
        const f = 1 / Math.tan(Math.PI / 6),
          a = 1280 / 900,
          n = 0.1,
          z = 100;
        return new Float32Array([
          f / a,
          0,
          0,
          0,
          0,
          f,
          0,
          0,
          0,
          0,
          (z + n) / (n - z),
          -1,
          0,
          0,
          (2 * z * n) / (n - z),
          0,
        ]);
      };
      const rayPose = () => {
        const p = controls.left.p,
          target = [0, 1.67, -0.9],
          delta = target.map((v, i) => v - p[i]),
          length = Math.hypot(...delta);
        const d = delta.map((v) => v / length),
          q = [d[1], -d[0], 0, 1 - d[2]],
          norm = Math.hypot(...q);
        return pose(
          p,
          q.map((v) => v / norm),
        );
      };
      const session = {
        visibilityState: "visible",
        environmentBlendMode: "alpha-blend",
        inputSources: sources,
        addEventListener(name, fn) {
          listeners[name] = fn;
        },
        async requestReferenceSpace() {
          return {
            addEventListener(name, fn) {
              referenceListeners[name] = fn;
            },
          };
        },
        updateRenderState() {},
        requestAnimationFrame(fn) {
          callback = fn;
        },
        async end() {
          listeners.end?.();
        },
      };
      Object.defineProperty(navigator, "xr", {
        configurable: true,
        value: {
          async isSessionSupported(mode) {
            return mode === "immersive-ar" && !window.__unsupported;
          },
          async requestSession(mode, options) {
            window.__xr.requests.push({ mode, options });
            return session;
          },
        },
      });
      window.XRWebGLLayer = class {
        constructor(s, gl) {
          gl.canvas.width = 1280;
          gl.canvas.height = 900;
          this.framebuffer = null;
          gl.canvas.id = "xr-test-canvas";
          gl.canvas.style.cssText =
            "position:fixed;inset:0;width:100vw;height:100vh;z-index:20;background:#111b27";
          document.body.append(gl.canvas);
        }
        getViewport() {
          return { x: 0, y: 0, width: 1280, height: 900 };
        }
      };
      window.__xr = {
        requests: [],
        controls,
        step(t) {
          const viewer = pose([0, 1.6, 0]);
          viewer.views = [
            {
              projectionMatrix: projection(),
              transform: { inverse: { matrix: translation([0, -1.6, 0]) } },
            },
          ];
          callback(t, {
            getViewerPose() {
              return viewer;
            },
            getPose(space) {
              if (space === "left-ray") return rayPose();
              const c = controls[space];
              return c ? pose(c.p, c.q) : null;
            },
          });
        },
        hide() {
          session.visibilityState = "hidden";
          listeners.visibilitychange?.();
        },
        show() {
          session.visibilityState = "visible";
          listeners.visibilitychange?.();
        },
        end() {
          document.getElementById("xr-test-canvas")?.remove();
          return session.end();
        },
      };
    });
    const page = await context.newPage(),
      errors = [];
    page.setDefaultTimeout(15000);
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(url + "/#ui-fixture-key");
    await page.getByRole("button", { name: "进入透视遥操", exact: true }).waitFor();
    await page.waitForFunction(() => !document.getElementById("enter").disabled);
    assert.equal(await page.locator("#enter:visible").count(), 1);
    assert.equal(await page.getByRole("heading", { name: "数据采集", exact: true }).count(), 1);
    await page.screenshot({ path: path.join(output, "workbench-clean.png"), fullPage: true });
    await page.screenshot({ path: path.join(output, "workbench-preview.png") });
    assert.equal(
      await page.getByRole("heading", { name: "手柄操作指南", exact: true }).isVisible(),
      true,
    );
    assert.equal(await page.locator(".guide-panel .key-card").count(), 8);
    assert.equal(await page.locator("#guideDialog").count(), 0);
    await page.locator("#taskDescription").fill("桌面取放验收");
    await page.getByRole("button", { name: "保存任务说明", exact: true }).click();
    await page.waitForFunction(
      () => document.getElementById("recordingMessage").textContent === "已完成",
    );
    await page.getByRole("button", { name: "采集样本", exact: true }).click();
    assert.equal(await page.locator(".sample-row").count(), 4);
    await page.screenshot({ path: path.join(output, "samples-clean.png"), fullPage: true });
    await page.getByRole("button", { name: "失败", exact: true }).click();
    assert.equal(await page.locator(".sample-row").count(), 1);
    await page.getByRole("button", { name: "全部", exact: true }).click();
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("不存在的样本");
    assert.equal(await page.getByRole("heading", { name: "没有匹配的样本" }).count(), 1);
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("");
    await page.locator(".sample-open").first().click();
    await page.getByRole("combobox", { name: "样本结果" }).selectOption("success");
    await page.getByRole("button", { name: "保存标注", exact: true }).click();
    await page.waitForFunction(
      () => document.getElementById("recordingMessage").textContent === "已完成",
    );
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "原厂包导出", exact: true }).click();
    const download = await downloadPromise;
    assert.ok(download.suggestedFilename().endsWith(".zip"));
    await page.locator(".sample-select").first().check();
    await page.getByRole("textbox", { name: "样本任务说明", exact: true }).fill("导出前修改的任务");
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("追踪");
    assert.equal(await page.locator(".sample-row").count(), 1);
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("");
    assert.equal(
      await page.getByRole("textbox", { name: "样本任务说明", exact: true }).inputValue(),
      "导出前修改的任务",
    );
    await page.getByRole("button", { name: "配置导出", exact: true }).click();
    await page.locator("#datasetName").fill("qu_lerobot");
    await page.getByRole("button", { name: "关闭导出设置", exact: true }).click();
    assert.equal(await page.locator("#selectionCount").innerText(), "1");
    await page.getByRole("button", { name: "配置导出", exact: true }).click();
    await page.getByRole("button", { name: "导出所选样本", exact: true }).click();
    await page.getByRole("button", { name: "下载 LeRobot ZIP", exact: true }).waitFor();
    const lrDownloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "下载 LeRobot ZIP", exact: true }).click();
    assert.ok((await lrDownloadPromise).suggestedFilename().endsWith(".zip"));
    const savedRows = await (
      await page.request.get(url + "/api/recordings", {
        headers: { Authorization: "Bearer ui-fixture-key" },
      })
    ).json();
    assert.equal(savedRows.episodes[0].description, "导出前修改的任务");
    await page.getByRole("button", { name: "采集样本", exact: true }).click();
    await page.getByRole("button", { name: "配置导出", exact: true }).click();
    await page.getByRole("button", { name: "导出所选样本", exact: true }).click();
    await page.waitForFunction(() =>
      document.getElementById("recordingMessage").textContent.includes("复用"),
    );
    const cachedJobs = await (
      await page.request.get(url + "/api/recordings/lerobot", {
        headers: { Authorization: "Bearer ui-fixture-key" },
      })
    ).json();
    assert.equal(cachedJobs.jobs.length, 1, "identical request must reuse completed export");
    assert.match(await page.locator("#exportJobs").innerText(), /已耗时/);
    await page.request.post(url + "/__test/jobs-demo", { data: { frame: 320 } });
    await page.getByRole("heading", { name: "示例：整理收纳盒", exact: true }).waitFor();
    const runningCard = page
      .locator(".job-card")
      .filter({ has: page.getByRole("heading", { name: "示例：整理收纳盒", exact: true }) });
    await runningCard.locator("summary").click();
    await page.request.post(url + "/__test/jobs-demo", { data: { frame: 420 } });
    await page.waitForFunction(() => document.querySelector(".job-card progress")?.value === 420);
    assert.equal(await runningCard.locator("details").getAttribute("open"), "");
    await page.screenshot({ path: path.join(output, "exports-active-error.png"), fullPage: true });
    assert.equal(await page.getByText("普通 VR").count(), 0);
    await page.screenshot({ path: path.join(output, "exports-desktop.png"), fullPage: true });
    await page.getByRole("button", { name: "采集样本", exact: true }).click();
    await page.screenshot({ path: path.join(output, "samples-desktop.png"), fullPage: true });
    await page.getByRole("button", { name: "工作台", exact: true }).click();
    await page.screenshot({ path: path.join(output, "connection-desktop.png"), fullPage: true });
    await page.setViewportSize({ width: 650, height: 1000 });
    await page.screenshot({ path: path.join(output, "connection-narrow.png"), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: path.join(output, "workbench-mobile.png"), fullPage: true });
    await page.getByRole("button", { name: "采集样本", exact: true }).click();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.screenshot({ path: path.join(output, "samples-mobile.png"), fullPage: true });
    await page.getByRole("button", { name: "配置导出", exact: true }).click();
    await page.screenshot({ path: path.join(output, "export-dialog-mobile.png") });
    await page.getByRole("button", { name: "关闭导出设置", exact: true }).click();
    await page.getByRole("button", { name: "工作台", exact: true }).click();
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.request.post(url + "/__test/recording", {
      data: {
        state: "recording",
        uid: "fixture-active-episode",
        duration_s: 65.2,
        input_paused: true,
      },
    });
    await page.waitForFunction(() =>
      document.getElementById("recordingState").textContent.includes("输入暂停"),
    );
    assert.equal(await page.locator("#stopRecording").isEnabled(), true);
    assert.equal(await page.locator("#recordingDuration").innerText(), "01:05");
    await page.screenshot({
      path: path.join(output, "recording-paused-desktop.png"),
      fullPage: true,
    });
    await page.request.post(url + "/__test/recording", { data: {} });
    await page.waitForFunction(
      () => document.getElementById("recordingBadge").textContent === "未录制",
    );

    // Deletion is exercised only against the fixture's disposable files.
    await page.getByRole("button", { name: "导出任务", exact: true }).click();
    const completed = page
      .locator(".job-card")
      .filter({ has: page.getByRole("heading", { name: "qu_lerobot", exact: true }) });
    await completed.getByRole("button", { name: "删除导出 qu_lerobot", exact: true }).click();
    await page.getByRole("button", { name: "取消", exact: true }).click();
    assert.equal(await completed.count(), 1);
    await completed.getByRole("checkbox").check();
    await page.getByRole("button", { name: "删除所选导出", exact: true }).click();
    await page.getByRole("button", { name: "确认删除", exact: true }).click();
    await page.waitForFunction(() => !document.getElementById("deleteDialog").open);
    assert.equal(await completed.count(), 0);
    await page.request.post(url + "/__test/many");
    await page.getByRole("button", { name: "采集样本", exact: true }).click();
    await page.getByRole("button", { name: "刷新样本 ↻", exact: true }).click();
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("批量删除测试");
    await page.waitForFunction(() => document.querySelectorAll(".sample-row").length === 20);
    await page.getByRole("button", { name: "清空选择", exact: true }).click();
    await page.getByRole("button", { name: "选择本页", exact: true }).click();
    await page
      .locator("#samplePagination")
      .getByRole("button", { name: "下一页", exact: true })
      .click();
    assert.equal(await page.locator(".sample-row").count(), 3);
    await page.getByRole("button", { name: "选择本页", exact: true }).click();
    assert.equal(await page.locator("#selectionCount").innerText(), "23");
    await page.getByRole("button", { name: "删除所选", exact: true }).click();
    await page.screenshot({ path: path.join(output, "delete-batch-confirm.png") });
    await page.getByRole("button", { name: "确认删除", exact: true }).click();
    await page.waitForFunction(() => !document.getElementById("deleteDialog").open);
    assert.equal(await page.locator(".sample-row").count(), 0);
    await page.getByRole("searchbox", { name: "搜索样本" }).fill("");
    assert.equal(
      await page.locator(".sample-row").count(),
      4,
      "deleting exports must preserve sources",
    );
    await page
      .locator(".sample-row")
      .first()
      .getByRole("button", { name: /删除样本/ })
      .click();
    await page.getByRole("button", { name: "确认删除", exact: true }).click();
    await page.waitForFunction(() => !document.getElementById("deleteDialog").open);
    assert.equal(await page.locator(".sample-row").count(), 3);
    await page.getByRole("button", { name: "工作台", exact: true }).click();

    // Exercise the real click handler, WebSocket request and input serialization.
    await page.getByRole("button", { name: "进入透视遥操", exact: true }).click();
    await page.waitForFunction(() => window.__xr.requests.length === 1);
    await page.waitForTimeout(100);
    await page.evaluate(() => window.__xr.step(100));
    await page.waitForFunction(async () =>
      (await (await fetch("/__test/messages")).json()).some((r) => r.op === "sample"),
    );
    await page.evaluate(() => window.__xr.step(220));
    await page.waitForTimeout(60);
    await page.evaluate(() => window.__xr.step(340));
    await page.screenshot({ path: path.join(output, "xr-panel-and-axes.png") });
    await page.evaluate(() => {
      window.__xr.controls.left.buttons[4] = 1;
      window.__xr.controls.left.buttons[1] = 0.9;
      window.__xr.step(460);
    });
    await page.waitForTimeout(60);
    await page.evaluate(() => {
      window.__xr.controls.left.p[0] += 0.18;
      window.__xr.controls.left.p[1] += 0.08;
      window.__xr.step(580);
    });
    await page.waitForTimeout(60);
    await page.evaluate(() => window.__xr.step(700));
    await page.screenshot({ path: path.join(output, "xr-panel-dragged.png") });
    const messages = await (await page.request.get(url + "/__test/messages")).json();
    const samples = messages.filter((r) => r.op === "sample"),
      dragged = samples.at(-1);
    assert.equal(dragged.left.buttons[4], 1, "X diagnostic value must remain intact");
    assert.equal(dragged.left.squeeze, 0.9, "UI drag must not release an active arm");
    assert.equal(dragged.left.trigger, 0.2, "UI drag must not change a claw target");
    for (const [i, v] of [-0.16, 1.48, -0.7].entries())
      assert.ok(Math.abs(dragged.left.p[i] - v) < 1e-10);
    assert.deepEqual(dragged.hand.axes, [0, 0, -0.3, 0.4]);
    assert.deepEqual(dragged.hand.p, [0.34, 1.4, -0.7]);
    assert.equal(dragged.hand.buttons[4], 0, "X drag must not generate A reset");
    assert.deepEqual(
      Object.keys(dragged).sort(),
      [
        "op",
        "ticket",
        "seq",
        "xr_ms",
        "sent_ms",
        "origin_ms",
        "pTracked",
        "tracked",
        "head",
        "left",
        "hand",
      ].sort(),
    );
    const requests = await page.evaluate(() => window.__xr.requests);
    assert.deepEqual(requests, [
      { mode: "immersive-ar", options: { requiredFeatures: ["local-floor"] } },
    ]);
    assert.equal(messages.filter((r) => r.op === "idle").length, 0, "dragging must not send idle");
    await page.evaluate(() => {
      window.__xr.controls.left.buttons[5] = 1;
      window.__xr.step(760);
    });
    await page.waitForTimeout(60);
    await page.evaluate(() => window.__xr.step(800));
    await page.screenshot({ path: path.join(output, "xr-recording.png") });
    const recorded = await (await page.request.get(url + "/__test/messages")).json();
    assert.equal(recorded.filter((r) => r.op === "sample").at(-1).left.buttons[5], 1);
    await page.evaluate(() => {
      window.__xr.hide();
      window.__xr.step(820);
    });
    await page.waitForTimeout(70);
    const hidden = await (await page.request.get(url + "/__test/messages")).json();
    assert.ok(hidden.some((r) => r.op === "idle" && r.reason === "visibility"));
    assert.equal(
      hidden.filter((r) => r.op === "sample").length,
      recorded.filter((r) => r.op === "sample").length,
    );
    await page.request.post(url + "/__test/disconnect");
    await page.waitForTimeout(100);
    assert.equal(
      await page.evaluate(() => window.__xr.requests.length),
      1,
      "transport loss must not end XR",
    );
    await page.evaluate(() => window.__xr.show());
    await page.waitForFunction(
      async () =>
        (await (await fetch("/__test/messages")).json()).filter((r) => r.op === "socket_connected")
          .length === 2,
    );
    await page.waitForTimeout(100);
    await page.evaluate(() => window.__xr.step(900));
    await page.waitForFunction(
      async () =>
        (await (await fetch("/__test/messages")).json()).filter((r) => r.op === "sample").at(-1)
          ?.xr_ms === 900,
    );
    assert.equal(
      await page.evaluate(() => window.__xr.requests.length),
      1,
      "resume must reuse the surviving XR session",
    );
    await page.evaluate(() => window.__xr.end());
    await page.waitForFunction(() => !document.getElementById("enter").disabled);
    for (const id of ["authentication", "controller", "bridge", "arms", "grippers"])
      assert.equal(await page.locator("#" + id).isVisible(), true);
    await page.request.post(url + "/__test/status", {
      data: { controller: "exited", bridge: { state: "unavailable" }, feedback: {} },
    });
    await page.evaluate(async () => {
      const module = await import("/quest_ui.js");
      await module.refreshStatus();
    });
    await page.waitForFunction(() =>
      document.getElementById("controller").textContent.includes("已退出"),
    );
    assert.match(await page.locator("#controller").innerText(), /已退出/);
    assert.match(await page.locator("#bridge").innerText(), /暂不可用/);
    await page.screenshot({
      path: path.join(output, "connection-unavailable.png"),
      fullPage: true,
    });
    await page.goto(url + "/vrdata-check#wrong-key");
    await page.waitForFunction(() =>
      document.getElementById("authentication").textContent.includes("认证失败"),
    );
    assert.equal(await page.locator("#enter").isDisabled(), true);
    assert.equal(errors.length, 0, errors.join("\n"));
    console.log(
      "Browser QA passed: single entry, status/error UI, actual WebGL rendering, XR lifecycle, raw input preserved during drag",
    );
    console.log("Screenshots:", output);
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
