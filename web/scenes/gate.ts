/** The hero: each parcel is one of the agent's calls, and the blue gate is Muster. */
import {
  CylinderGeometry,
  Group,
  InstancedMesh,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  PlaneGeometry,
  Quaternion,
  Vector3,
} from "three";

import {
  answerOf,
  badge,
  BLUE,
  board,
  box,
  CARDBOARD,
  ease,
  pop,
  stage,
  TINT,
  type Stage,
} from "./kit";

const GAP = 3; // seconds between parcels
const START = -9;
const ARRIVE = 4.2; // when a parcel reaches the gate
const LEAVE = 5; // when it moves on, with its answer
const DECK = 0.62; // the height parcels ride at
const SIZES = [
  [1.35, 0.95, 1.1],
  [1.1, 1.15, 1.0],
  [1.5, 0.75, 1.15],
  [1.2, 0.9, 1.2],
];

/** `onCall` hears which call has just been given its answer. */
export function gate(verdicts: string[], onCall: (index: number) => void): Stage {
  const set = stage(new Vector3(-5.5, 8.6, 13), new Vector3(1.0, 0.95, 0.1), 9.8, 7.6);
  const { scene } = set;

  const belt = new Group();
  for (const z of [-0.98, 0.98]) {
    const rail = box(26, 0.3, 0.14, "#aebbe0", 0.05);
    rail.position.set(0, 0.5, z);
    belt.add(rail);
  }
  const rollers = new InstancedMesh(
    new CylinderGeometry(0.13, 0.13, 1.84, 14),
    new MeshStandardMaterial({ color: "#f5f7ff", roughness: 0.45, metalness: 0.15 }),
    66,
  );
  const lying = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), Math.PI / 2);
  for (let index = 0; index < rollers.count; index++) {
    const at = new Vector3(-12.8 + index * 0.39, 0.48, 0);
    rollers.setMatrixAt(index, new Matrix4().compose(at, lying, new Vector3(1, 1, 1)));
  }
  rollers.castShadow = rollers.receiveShadow = true;
  belt.add(rollers);
  for (let x = -11; x <= 11; x += 3.7) {
    for (const z of [-0.9, 0.9]) {
      const leg = box(0.16, 0.5, 0.16, "#93a2cf", 0.04);
      leg.position.set(x, 0.25, z);
      belt.add(leg);
    }
  }
  scene.add(belt);

  const arch = new Group();
  for (const z of [-1.4, 1.4]) {
    const post = box(0.62, 2.9, 0.42, BLUE, 0.12);
    post.position.set(0, 1.45, z);
    arch.add(post);
  }
  const top = box(0.62, 0.52, 3.22, BLUE, 0.12);
  top.position.y = 2.95;
  arch.add(top);
  const lamp = new MeshBasicMaterial({ color: "#ffffff" });
  for (const x of [-0.33, 0.33]) {
    const strip = new Mesh(new PlaneGeometry(2.5, 0.12), lamp);
    strip.position.set(x, 2.95, 0);
    strip.rotation.y = x < 0 ? -Math.PI / 2 : Math.PI / 2;
    arch.add(strip);
  }
  const beam = new Mesh(
    new PlaneGeometry(2.36, 0.09),
    new MeshBasicMaterial({ color: "#6f8bff", transparent: true, depthWrite: false }),
  );
  const curtain = new Mesh(
    new PlaneGeometry(2.36, 2.1),
    new MeshBasicMaterial({ color: "#6f8bff", transparent: true, side: 2, depthWrite: false }),
  );
  beam.rotation.y = curtain.rotation.y = -Math.PI / 2;
  curtain.position.y = 1.67;
  arch.add(beam, curtain);
  scene.add(arch);

  // Where parcels that did not get a yes are put aside: a person's tray in front, a reject tray behind.
  const seen = { ALLOW: 0, ASK: 0, BLOCK: 0 };
  const cardboard = board();
  const parcels = verdicts.map((verdict, index) => {
    const answer = answerOf(verdict);
    const slot = seen[answer]++;
    const [width, height, depth] = SIZES[index % SIZES.length];
    const group = new Group();
    const carton = box(width, height, depth, CARDBOARD, 0.05);
    carton.material.map = cardboard;
    carton.material.roughness = 0.95;
    carton.position.y = height / 2;
    const tape = box(width + 0.012, height + 0.012, 0.2, "#f2cf9f", 0.05);
    tape.position.y = height / 2;
    tape.castShadow = false;
    const label = new Mesh(
      new PlaneGeometry(0.46, 0.34),
      new MeshStandardMaterial({ color: "#ffffff", roughness: 0.9 }),
    );
    label.position.set(width * 0.2, height * 0.56, depth / 2 + 0.012);
    const line = new Mesh(
      new PlaneGeometry(0.3, 0.05),
      new MeshBasicMaterial({ color: "#8f9cc7" }),
    );
    line.position.set(width * 0.2, height * 0.56 + 0.05, depth / 2 + 0.016);
    const shorter = line.clone();
    shorter.scale.x = 0.6;
    shorter.position.x -= 0.06;
    shorter.position.y -= 0.12;
    const mark = badge(answer, 0.78);
    group.add(carton, tape, label, line, shorter, mark);
    scene.add(group);
    return { answer, slot, height, group, mark, aside: 2.5 + slot * 1.9 };
  });
  for (const [answer, z, color, edge] of [
    ["ASK", 2.5, "#ffedd0", TINT.ASK],
    ["BLOCK", -2.5, "#fbdfe3", TINT.BLOCK],
  ] as const) {
    if (!seen[answer]) continue;
    const length = seen[answer] * 1.9 + 0.3;
    const rim = box(length + 0.14, 0.16, 1.94, edge, 0.08);
    const tray = box(length, 0.2, 1.8, color, 0.08);
    rim.position.set(2.5 + ((seen[answer] - 1) * 1.9) / 2, 0.08, z);
    tray.position.copy(rim.position).setY(0.1);
    scene.add(rim, tray);
  }

  const cycle = Math.max(verdicts.length, 1) * GAP;
  let last = -1;

  return {
    ...set,
    rest() {
      this.update(ARRIVE + GAP * Math.max(verdicts.length - 1, 0) + 2.6);
    },
    update(seconds) {
      set.lean();
      let light = "#ffffff";
      let scan = 0;
      let current = -1;
      parcels.forEach(({ answer, height, group, mark, aside }, index) => {
        const since = seconds - index * GAP;
        const now = since < 0 ? -1 : since % cycle;
        group.visible = now >= 0;
        if (now < 0) return;

        const rolled = Math.min(now / ARRIVE, 1);
        // Steady speed, then a short brake as it reaches the gate.
        let x = START * (1 - rolled) * (1 + 0.18 * rolled);
        let y = DECK;
        let z = 0;
        let size = ease(now, 0, 0.5);
        const out = now - LEAVE;
        if (out > 0) {
          if (answer === "ALLOW") {
            x = 2.3 * out * ease(out, 0, 0.9);
            size = 1 - ease(x, 9.5, 1.4);
          } else {
            const side = answer === "ASK" ? 2.5 : -2.5;
            const along = 0.55 + aside * 0.3;
            x = aside * ease(out, 0, along);
            const across = ease(out, along * 0.8, 0.8);
            z = side * across;
            y = DECK + Math.sin(across * Math.PI) * 0.35 - (DECK - 0.2) * across ** 2;
            size = 1 - ease(now, cycle - 0.7, 0.6);
          }
        }
        group.position.set(x, y, z);
        group.scale.setScalar(Math.max(size, 0.001));
        group.visible = size > 0.01;

        const shown = pop(now, LEAVE - 0.2, 0.45);
        mark.visible = now > LEAVE - 0.2;
        mark.scale.setScalar(Math.max(0.78 * shown, 0.001));
        mark.position.y = height + 0.62;

        if (now > ARRIVE - 0.55 && now < LEAVE - 0.15) scan = (now - ARRIVE + 0.55) / 1.2;
        if (now > LEAVE - 0.2 && now < LEAVE + 1.6) light = TINT[answer];
        if (now > LEAVE - 0.2 && now < LEAVE - 0.2 + GAP) current = index;
      });

      lamp.color.set(light);
      const glow = Math.sin(Math.min(scan, 1) * Math.PI);
      curtain.material.opacity = 0.05 + glow * 0.2;
      beam.material.opacity = glow;
      beam.position.set(0, 2.6 - 1.85 * scan, 0);
      if (current !== last && current >= 0) onCall(current);
      if (current >= 0) last = current;
    },
  };
}
