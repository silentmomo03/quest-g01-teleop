import assert from "node:assert/strict";
import { PanelPlacement, AXES, rotate, cylinder } from "../ui_spatial.js";

const viewer = { p: [0, 1.6, 0], q: [0, 0, 0, 1] };
const hand = {
  p: [0, 1.5, -0.5],
  q: [0, 0, 0, 1],
  tracked: true,
  buttons: [0.4, 0.7, 0, 0, 0, 0],
  trigger: 0.4,
  squeeze: 0.7,
};
const panel = new PanelPlacement();
panel.initialize(viewer);
const headerY = panel.pose.p[1] + panel.height / 2 - panel.headerHeight / 2;
const pointer = { p: [0, headerY, -0.5], q: [0, 0, 0, 1] };
panel.update(viewer, hand, pointer);
assert.equal(panel.hover, true);
const original = structuredClone(panel.pose);
const pressed = structuredClone(hand);
pressed.buttons[4] = 1;
const raw = structuredClone(pressed);
panel.update(viewer, pressed, pointer);
assert.ok(panel.drag);
assert.deepEqual(panel.pose, original, "grab must not jump");
assert.deepEqual(pressed, raw, "UI must not mutate control input");
const moved = { ...pressed, p: [0.2, 1.6, -0.65] };
const movedPointer = { p: [0.2, headerY + 0.1, -0.65], q: [0, 0, 0, 1] };
panel.update(viewer, moved, movedPointer);
for (const [i, delta] of [0.2, 0.1, -0.15].entries())
  assert.ok(Math.abs(panel.pose.p[i] - original.p[i] - delta) < 1e-9);
const placed = structuredClone(panel.pose);
panel.update(viewer, { ...moved, buttons: hand.buttons }, movedPointer);
assert.equal(panel.drag, null);
panel.update({ ...viewer, p: [1, 1.7, 0] }, hand, pointer);
assert.deepEqual(panel.pose, placed, "placed panel must stay in the reference space");
panel.cancel();
panel.update(viewer, { ...pressed, p: [0, 1.5, -0.5] }, null);
assert.equal(panel.drag, null);
panel.update(viewer, pressed, pointer);
assert.equal(panel.drag, null, "lost tracking must not restart a held X drag");
assert.equal(new PanelPlacement().pose, null, "new XR session resets panel placement");

const rotationPanel = new PanelPlacement();
rotationPanel.update(viewer, hand, pointer);
rotationPanel.update(viewer, pressed, pointer);
const initial = structuredClone(rotationPanel.pose),
  distance = rotationPanel.drag.distance;
const angle = (20 * Math.PI) / 180;
const rotated = { ...pointer, q: [0, Math.sin(angle / 2), 0, Math.cos(angle / 2)] };
const frozenInput = structuredClone(pressed);
rotationPanel.update(viewer, pressed, rotated);
assert.ok(Math.abs(rotationPanel.pose.p[0] - initial.p[0] + distance * Math.sin(angle)) < 1e-9);
assert.ok(
  Math.abs(rotationPanel.pose.p[0] - initial.p[0]) > 0.13,
  "wrist-only rotation must move the panel",
);
assert.deepEqual(rotationPanel.pose.q, initial.q, "drag must preserve readable orientation");
assert.deepEqual(pressed, frozenInput, "wrist drag must not change controller data");
const hit = rotationPanel.intersect(rotated);
assert.ok(hit?.header, "the same point must stay under the pointer");
assert.ok(Math.abs(hit.distance - distance) < 1e-9);
rotationPanel.update(viewer, pressed, pointer);
for (let i = 0; i < 3; i++)
  assert.ok(
    Math.abs(rotationPanel.pose.p[i] - initial.p[i]) < 1e-9,
    "reversing rotation must return without drift",
  );

for (const [i, axis] of AXES.entries()) {
  const direction = rotate(axis.q, [0, 1, 0]);
  for (let j = 0; j < 3; j++)
    assert.ok(Math.abs(direction[j] - (i === j ? 1 : 0)) < 1e-6, axis.name);
}
for (const geometry of [cylinder(0.0045, 0.065), cylinder(0.01, 0.022, 0)]) {
  assert.equal(geometry.length % 18, 0);
  assert.ok([...geometry].every(Number.isFinite));
}
console.log(
  "Spatial UI passed: axes, grab, translate, release, tracking loss, session reset, unchanged raw input",
);
