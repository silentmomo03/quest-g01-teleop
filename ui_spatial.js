// Spatial UI only. This module never writes to the control transport.
export function multiplyMatrix(a, b) {
  const result = new Float32Array(16);
  for (let column = 0; column < 4; column++) {
    for (let row = 0; row < 4; row++) {
      for (let k = 0; k < 4; k++) result[column * 4 + row] += a[k * 4 + row] * b[column * 4 + k];
    }
  }
  return result;
}

export function poseMatrix(p, q, scale = [1, 1, 1]) {
  const [x, y, z, w] = q;
  return new Float32Array([
    (1 - 2 * (y * y + z * z)) * scale[0],
    2 * (x * y + z * w) * scale[0],
    2 * (x * z - y * w) * scale[0],
    0,
    2 * (x * y - z * w) * scale[1],
    (1 - 2 * (x * x + z * z)) * scale[1],
    2 * (y * z + x * w) * scale[1],
    0,
    2 * (x * z + y * w) * scale[2],
    2 * (y * z - x * w) * scale[2],
    (1 - 2 * (x * x + y * y)) * scale[2],
    0,
    ...p,
    1,
  ]);
}

export function multiplyQuaternion(a, b) {
  const [x, y, z, w] = a,
    [i, j, k, s] = b;
  return [
    w * i + x * s + y * k - z * j,
    w * j - x * k + y * s + z * i,
    w * k + x * j - y * i + z * s,
    w * s - x * i - y * j - z * k,
  ];
}

export function rotate(q, v) {
  return multiplyQuaternion(multiplyQuaternion(q, [...v, 0]), [-q[0], -q[1], -q[2], q[3]]).slice(
    0,
    3,
  );
}

const add = (a, b) => a.map((v, i) => v + b[i]);
const subtract = (a, b) => a.map((v, i) => v - b[i]);
const dot = (a, b) => a.reduce((sum, v, i) => sum + v * b[i], 0);

export class PanelPlacement {
  constructor() {
    this.width = 0.78;
    this.height = (0.78 * 500) / 1024;
    this.headerHeight = (this.height * 64) / 500;
    this.pose = null;
    this.drag = null;
    this.hover = false;
    this.hit = null;
    this.wasPressed = true;
  }

  initialize(viewer) {
    if (this.pose || !viewer) return;
    const forward = rotate(viewer.q, [0, 0, -1]);
    const yaw = Math.atan2(-forward[0], -forward[2]);
    const q = [0, Math.sin(yaw / 2), 0, Math.cos(yaw / 2)];
    this.pose = { p: add(viewer.p, rotate(q, [0, -0.1, -0.9])), q };
  }

  intersect(pointer) {
    if (!this.pose || !pointer) return null;
    const origin = pointer.p,
      direction = rotate(pointer.q, [0, 0, -1]);
    const normal = rotate(this.pose.q, [0, 0, 1]);
    const denominator = dot(direction, normal);
    if (Math.abs(denominator) < 0.00001) return null;
    const distance = dot(subtract(this.pose.p, origin), normal) / denominator;
    if (distance <= 0) return null;
    const point = add(
      origin,
      direction.map((v) => v * distance),
    );
    const q = this.pose.q;
    const local = rotate([-q[0], -q[1], -q[2], q[3]], subtract(point, this.pose.p));
    if (Math.abs(local[0]) > this.width / 2 || Math.abs(local[1]) > this.height / 2) return null;
    return { point, distance, header: local[1] >= this.height / 2 - this.headerHeight };
  }

  update(viewer, hand, pointer) {
    this.initialize(viewer);
    if (!hand?.tracked || !pointer) {
      this.cancel();
      return;
    }
    const pressed = (hand.buttons?.[4] || 0) > 0.5;
    this.hit = this.intersect(pointer);
    this.hover = !!this.hit?.header;
    if (pressed && !this.wasPressed && this.hover) {
      this.drag = { distance: this.hit.distance, offset: subtract(this.hit.point, this.pose.p) };
    }
    if (this.drag && pressed) {
      const direction = rotate(pointer.q, [0, 0, -1]);
      const point = add(
        pointer.p,
        direction.map((value) => value * this.drag.distance),
      );
      this.pose.p = subtract(point, this.drag.offset);
      this.hit = { point, distance: this.drag.distance, header: true };
    }
    if (!pressed) this.drag = null;
    this.wasPressed = pressed;
  }

  cancel() {
    this.drag = null;
    this.hover = false;
    this.hit = null;
    // Reacquiring tracking with X already down must not grab the panel.
    this.wasPressed = true;
  }
}

export function cylinder(radius, height, tipRadius = radius, segments = 16) {
  const vertices = [];
  const vertex = (p, n) => vertices.push(...p, ...n);
  const slope = (radius - tipRadius) / height;
  const length = Math.hypot(1, slope);
  for (let i = 0; i < segments; i++) {
    const a = (i * 2 * Math.PI) / segments,
      b = ((i + 1) * 2 * Math.PI) / segments;
    const bottomA = [radius * Math.cos(a), 0, radius * Math.sin(a)];
    const bottomB = [radius * Math.cos(b), 0, radius * Math.sin(b)];
    const topA = [tipRadius * Math.cos(a), height, tipRadius * Math.sin(a)];
    const topB = [tipRadius * Math.cos(b), height, tipRadius * Math.sin(b)];
    const normalA = [Math.cos(a) / length, slope / length, Math.sin(a) / length];
    const normalB = [Math.cos(b) / length, slope / length, Math.sin(b) / length];
    vertex(bottomA, normalA);
    vertex(topA, normalA);
    vertex(bottomB, normalB);
    vertex(bottomB, normalB);
    vertex(topA, normalA);
    vertex(topB, normalB);
    vertex([0, 0, 0], [0, -1, 0]);
    vertex(bottomB, [0, -1, 0]);
    vertex(bottomA, [0, -1, 0]);
    vertex([0, height, 0], [0, 1, 0]);
    vertex(topA, [0, 1, 0]);
    vertex(topB, [0, 1, 0]);
  }
  return new Float32Array(vertices);
}

const half = Math.SQRT1_2;
export const AXES = [
  { name: "X", q: [0, 0, -half, half], color: [0.98, 0.3, 0.32, 1], end: [0.09, 0, 0] },
  { name: "Y", q: [0, 0, 0, 1], color: [0.35, 0.88, 0.56, 1], end: [0, 0.09, 0] },
  { name: "Z", q: [half, 0, 0, half], color: [0.31, 0.58, 1, 1], end: [0, 0, 0.09] },
];

export class SpatialView {
  constructor(gl) {
    this.gl = gl;
    this.panel = new PanelPlacement();
    this.lastText = -Infinity;
    this.lastPanelState = "";
    const shader = (type, source) => {
      const result = gl.createShader(type);
      gl.shaderSource(result, source);
      gl.compileShader(result);
      if (!gl.getShaderParameter(result, gl.COMPILE_STATUS))
        throw Error(gl.getShaderInfoLog(result));
      return result;
    };
    this.program = gl.createProgram();
    gl.attachShader(
      this.program,
      shader(
        gl.VERTEX_SHADER,
        "attribute vec3 position;attribute vec3 normal;uniform mat4 transform;uniform mat4 model;" +
          "varying vec2 uv;varying float light;void main(){gl_Position=transform*vec4(position,1.0);" +
          "uv=position.xy+0.5;light=0.6+0.4*max(dot(normalize(mat3(model)*normal),normalize(vec3(.3,.6,1.0))),0.0);}",
      ),
    );
    gl.attachShader(
      this.program,
      shader(
        gl.FRAGMENT_SHADER,
        "precision mediump float;uniform vec4 color;uniform bool useTexture;uniform sampler2D panel;" +
          "varying vec2 uv;varying float light;void main(){gl_FragColor=useTexture?texture2D(panel,uv):vec4(color.rgb*light,color.a);}",
      ),
    );
    gl.linkProgram(this.program);
    if (!gl.getProgramParameter(this.program, gl.LINK_STATUS))
      throw Error(gl.getProgramInfoLog(this.program));
    this.position = gl.getAttribLocation(this.program, "position");
    this.normal = gl.getAttribLocation(this.program, "normal");
    this.transform = gl.getUniformLocation(this.program, "transform");
    this.model = gl.getUniformLocation(this.program, "model");
    this.color = gl.getUniformLocation(this.program, "color");
    this.useTexture = gl.getUniformLocation(this.program, "useTexture");
    this.shaft = this.mesh(cylinder(0.0045, 0.065));
    this.arrow = this.mesh(cylinder(0.01, 0.022, 0));
    this.hub = this.mesh(cylinder(0.012, 0.006));
    this.ray = this.mesh(cylinder(0.001, 1, 0.001, 8));
    const quad = [];
    for (const p of [
      [-0.5, -0.5, 0],
      [0.5, -0.5, 0],
      [0.5, 0.5, 0],
      [-0.5, -0.5, 0],
      [0.5, 0.5, 0],
      [-0.5, 0.5, 0],
    ])
      quad.push(...p, 0, 0, 1);
    this.quad = this.mesh(new Float32Array(quad));
    this.canvas = document.createElement("canvas");
    this.canvas.width = 1024;
    this.canvas.height = 500;
    this.context = this.canvas.getContext("2d");
    this.texture = this.makeTexture(this.canvas);
    this.labels = {};
    for (const label of ["L", "R", "X", "Y", "Z"]) {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 96;
      const c = canvas.getContext("2d");
      c.fillStyle = "rgba(8,18,28,.85)";
      c.fillRect(0, 0, 96, 96);
      c.font = "bold 64px sans-serif";
      c.textAlign = "center";
      c.textBaseline = "middle";
      c.fillStyle = label === "L" ? "#66dfd0" : label === "R" ? "#ffb77b" : "#fff";
      c.fillText(label, 48, 50);
      this.labels[label] = this.makeTexture(canvas);
    }
  }

  mesh(vertices) {
    const gl = this.gl,
      buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, vertices, gl.STATIC_DRAW);
    return { buffer, count: vertices.length / 6 };
  }

  makeTexture(canvas) {
    const gl = this.gl,
      texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    this.upload(texture, canvas);
    return texture;
  }

  upload(texture, canvas) {
    const gl = this.gl;
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, canvas);
  }

  drawMesh(mesh, vp, pose, color, scale = [1, 1, 1], texture = null) {
    const gl = this.gl,
      model = poseMatrix(pose.p, pose.q, scale);
    gl.bindBuffer(gl.ARRAY_BUFFER, mesh.buffer);
    gl.vertexAttribPointer(this.position, 3, gl.FLOAT, false, 24, 0);
    gl.vertexAttribPointer(this.normal, 3, gl.FLOAT, false, 24, 12);
    gl.uniformMatrix4fv(this.model, false, model);
    gl.uniformMatrix4fv(this.transform, false, multiplyMatrix(vp, model));
    gl.uniform4fv(this.color, color);
    gl.uniform1i(this.useTexture, texture ? 1 : 0);
    if (texture) gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.drawArrays(gl.TRIANGLES, 0, mesh.count);
  }

  updateText(time, result, lastAck, lastPress) {
    const interaction = this.panel.drag ? "drag" : this.panel.hover ? "hover" : "idle";
    if (time - this.lastText < 100 && interaction === this.lastPanelState) return;
    this.lastText = time;
    this.lastPanelState = interaction;
    const c = this.context,
      rows = result?.vr_data?.vr_controller_states;
    const current = Array.isArray(rows) && rows.length === 3 && performance.now() - lastAck < 1000;
    c.clearRect(0, 0, 1024, 500);
    c.fillStyle = "rgba(9,20,30,.95)";
    c.fillRect(0, 0, 1024, 500);
    c.fillStyle = this.panel.drag ? "#20574f" : this.panel.hover ? "#284957" : "#172e3d";
    c.fillRect(0, 0, 1024, 64);
    c.fillStyle = "#eaf2f6";
    c.font = "bold 28px sans-serif";
    c.fillText("G01 遥操", 24, 42);
    c.font = "24px sans-serif";
    c.textAlign = "right";
    c.fillText(this.panel.drag ? "移动面板 · 松开 X 放置" : "左手指向此栏 · 按住 X 拖动", 998, 41);
    c.textAlign = "left";
    c.font = "24px sans-serif";
    c.fillStyle = current ? "#75e2bd" : "#ffd39c";
    const rec = result?.recording,
      labels = {
        starting: "启动录制",
        recording: "● 录制中",
        stopping: "结束录制",
        processing: "整理文件",
        saved: "已保存",
        saved_with_warnings: "已保存 · 请检查提示",
        error: "采集异常",
      };
    const recordingText =
      rec && rec.state !== "idle"
        ? (labels[rec.state] || rec.state) +
          (rec.state === "recording" && rec.input_paused ? " · 输入暂停，采集继续" : "") +
          " · " +
          rec.duration_s +
          " 秒 · " +
          (rec.error || rec.uid?.slice(0, 8) || "")
        : "Y 开始／结束采集";
    c.fillText(
      performance.now() - lastAck < 1000 && rec
        ? recordingText
        : rows
          ? "输入连接待恢复；采集状态重连后更新"
          : result?.state || "等待 G01 输入",
      24,
      103,
      974,
    );
    if (current) {
      for (let i = 0; i < 2; i++) {
        const h = rows[i],
          x = 24 + 510 * i,
          keys = i ? ["A", "B"] : ["X", "Y"];
        c.fillStyle = i ? "#ffbc7b" : "#68dfd2";
        c.font = "bold 27px sans-serif";
        c.fillText((i ? "右手 R" : "左手 L") + (result.hands?.[h.name] ? "" : " · 未追踪"), x, 148);
        c.fillStyle = "#edf4fa";
        c.font = "23px sans-serif";
        c.fillText(
          keys[0] +
            " " +
            (h.key_one ? "按下" : "松开") +
            "   " +
            keys[1] +
            " " +
            (h.key_two ? "按下" : "松开"),
          x,
          187,
        );
        c.fillText(
          "侧握 " +
            Math.round(h.hand_trig * 100) +
            "%   扳机 " +
            Math.round(h.index_trig * 100) +
            "%",
          x,
          222,
        );
        c.fillText(
          "摇杆 " +
            h.axis_x.toFixed(2) +
            " / " +
            h.axis_y.toFixed(2) +
            "   " +
            (h.axis_click ? "按下" : "松开"),
          x,
          257,
        );
      }
      c.fillStyle = "#a5bbc9";
      c.font = "21px sans-serif";
      const controls = result.factory_route?.controls;
      c.fillText(
        controls?.resetting
          ? "双臂复位中"
          : "A 双臂复位 · 左摇杆按住移动 · 右摇杆转头 · B 按住调腰",
        24,
        299,
        976,
      );
      const route = result.factory_route;
      if (route) {
        c.fillStyle = "#d9e4eb";
        c.font = "22px sans-serif";
        c.fillText("关节目标 / 实测（°）", 24, 340);
        const angles = (r) =>
          r?.value.map((q) => ((q * 180) / Math.PI).toFixed(0)).join(" ") || "—";
        for (const [i, side] of ["left", "right"].entries()) {
          const x = 24 + i * 510,
            jaw = side + "_jaw",
            value = route.commands[jaw]?.value;
          c.fillText("目标 " + angles(route.commands[side]), x, 377, 478);
          c.fillText("实测 " + angles(route.actual[side]), x, 412, 478);
          c.fillText(
            "夹爪 " +
              (Number.isFinite(value) ? Math.round(value * 100) + "%" : "—") +
              " / " +
              (route.actual[jaw]?.value.toFixed(1) ?? "—") +
              " mm",
            x,
            447,
            478,
          );
        }
        const ages = Object.values(route.actual)
          .map((r) => r.age_ms)
          .filter(Number.isFinite);
        c.font = "19px sans-serif";
        c.fillStyle = "#a5bbc9";
        if (Number.isFinite(controls?.linear)) {
          const deg = (a) => ((a * 180) / Math.PI).toFixed(0);
          c.fillText(
            "底盘 " +
              controls.linear.toFixed(2) +
              " m/s / " +
              controls.angular.toFixed(2) +
              " rad/s" +
              " · 头目标 " +
              controls.head.map(deg).join(" / ") +
              "° · 腰目标 " +
              controls.waist[0].toFixed(2) +
              " m / " +
              deg(controls.waist[1]) +
              "°",
            24,
            480,
            976,
          );
        } else
          c.fillText(
            ages.length ? "实测更新 " + Math.round(Math.max(...ages)) + " ms 前" : "等待硬件实测",
            24,
            480,
          );
      }
    }
    this.upload(this.texture, this.canvas);
  }

  draw(eye, viewer, viewport, hands, pointer, time, result, lastAck, lastPress) {
    const gl = this.gl;
    this.updateText(time, result, lastAck, lastPress);
    gl.viewport(viewport.x, viewport.y, viewport.width, viewport.height);
    gl.disable(gl.SCISSOR_TEST);
    gl.useProgram(this.program);
    gl.enableVertexAttribArray(this.position);
    gl.enableVertexAttribArray(this.normal);
    gl.activeTexture(gl.TEXTURE0);
    gl.enable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    const vp = multiplyMatrix(eye.projectionMatrix, eye.transform.inverse.matrix);
    const face = [
      viewer.transform.orientation.x,
      viewer.transform.orientation.y,
      viewer.transform.orientation.z,
      viewer.transform.orientation.w,
    ];
    for (let i = 0; i < 2; i++) {
      const hand = hands[i];
      if (!hand?.tracked) continue;
      this.drawMesh(this.hub, vp, hand, i ? [1, 0.65, 0.3, 1] : [0.2, 0.9, 0.8, 1]);
      for (const axis of AXES) {
        const q = multiplyQuaternion(hand.q, axis.q);
        this.drawMesh(this.shaft, vp, { p: hand.p, q }, axis.color);
        this.drawMesh(this.arrow, vp, { p: add(hand.p, rotate(q, [0, 0.065, 0])), q }, axis.color);
        this.drawMesh(
          this.quad,
          vp,
          { p: add(hand.p, rotate(hand.q, axis.end)), q: face },
          [1, 1, 1, 1],
          [0.019, 0.019, 1],
          this.labels[axis.name],
        );
      }
      this.drawMesh(
        this.quad,
        vp,
        { p: add(hand.p, [0, -0.028, 0]), q: face },
        [1, 1, 1, 1],
        [0.025, 0.025, 1],
        this.labels[i ? "R" : "L"],
      );
    }
    if (this.panel.pose) {
      this.drawMesh(
        this.quad,
        vp,
        this.panel.pose,
        [1, 1, 1, 1],
        [this.panel.width, this.panel.height, 1],
        this.texture,
      );
    }
    if (pointer && this.panel.hit) {
      const delta = subtract(this.panel.hit.point, pointer.p),
        length = Math.hypot(...delta);
      if (length > 0) {
        const direction = delta.map((v) => v / length),
          cross = [direction[2], 0, -direction[0]];
        const q = direction[1] < -0.99999 ? [1, 0, 0, 0] : [...cross, 1 + direction[1]];
        const norm = Math.hypot(...q);
        this.drawMesh(
          this.ray,
          vp,
          { p: pointer.p, q: q.map((v) => v / norm) },
          this.panel.hover || this.panel.drag ? [0.4, 1, 0.8, 0.9] : [0.8, 0.9, 1, 0.4],
          [1, length, 1],
        );
      }
    }
    gl.disable(gl.BLEND);
  }

  dispose() {
    const gl = this.gl;
    for (const mesh of [this.shaft, this.arrow, this.hub, this.ray, this.quad])
      gl.deleteBuffer(mesh.buffer);
    for (const texture of [this.texture, ...Object.values(this.labels)]) gl.deleteTexture(texture);
    gl.deleteProgram(this.program);
  }
}
