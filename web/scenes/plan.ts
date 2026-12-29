/** "How it works" as one object: a plan that is written, signed, checked against and recorded. */
import { CylinderGeometry, Group, Mesh, MeshStandardMaterial, TorusGeometry, Vector3 } from "three";

import { badge, BLUE, box, clamp, ease, INK, pop, stage, type Stage } from "./kit";

const LINES = [1.9, 1.5, 1.75, 1.3];
const lineZ = (index: number) => -1.05 + index * 0.52;

/** `go` starts one of the four steps from its beginning. */
export function plan(): Stage {
  const set = stage(new Vector3(-4.6, 9, 10), new Vector3(0.25, 0.35, 0.35), 6.9, 6.2);
  const { scene } = set;

  const sheet = new Group();
  const clipboard = box(3.7, 0.2, 4.7, "#17278f", 0.1);
  clipboard.position.set(0, -0.1, -0.15);
  const clip = box(1.3, 0.24, 0.42, "#c3cdec", 0.1);
  clip.position.set(0, 0.14, -2.2);
  sheet.add(clipboard, clip);
  sheet.position.y = 0.2;
  const paper = box(3.1, 0.12, 3.9, "#ffffff", 0.06);
  paper.position.y = 0.06;
  const heading = box(1.3, 0.07, 0.22, INK, 0.03);
  heading.position.set(-0.6, 0.14, -1.55);
  sheet.add(paper, heading);
  const rows = LINES.map((length, index) => {
    const row = box(length, 0.12, 0.24, "#8ea2ee", 0.05);
    row.position.set(-1.25 + length / 2, 0.16, lineZ(index));
    sheet.add(row);
    return row;
  });
  scene.add(sheet);

  const seal = new Group();
  const wax = new Mesh(
    new CylinderGeometry(0.46, 0.46, 0.09, 40),
    new MeshStandardMaterial({ color: BLUE, roughness: 0.5 }),
  );
  const ring = new Mesh(
    new TorusGeometry(0.33, 0.035, 10, 40),
    new MeshStandardMaterial({ color: "#ffffff" }),
  );
  ring.rotation.x = Math.PI / 2;
  ring.position.y = 0.05;
  seal.add(wax, ring);
  seal.position.set(0.85, 0.16, 1.3);
  wax.receiveShadow = true;
  sheet.add(seal);

  const stamp = new Group();
  const foot = new Mesh(
    new CylinderGeometry(0.5, 0.54, 0.34, 40),
    new MeshStandardMaterial({ color: INK, roughness: 0.4 }),
  );
  const grip = new Mesh(
    new CylinderGeometry(0.2, 0.3, 1.15, 32),
    new MeshStandardMaterial({ color: "#e0a068", roughness: 0.5 }),
  );
  foot.position.y = 0.17;
  grip.position.y = 0.9;
  for (const part of [foot, grip]) part.castShadow = true;
  stamp.add(foot, grip);
  scene.add(stamp);

  // Two calls: one matches the second line of the plan, one matches nothing.
  const calls = (["ALLOW", "BLOCK"] as const).map((answer) => {
    const group = new Group();
    const card = box(1.75, 0.16, 0.6, answer === "ALLOW" ? "#bfe9d2" : "#f8c3cb", 0.07);
    const mark = badge(answer, 0.62);
    mark.position.set(0.95, 0.4, 0);
    group.add(card, mark);
    scene.add(group);
    return { group, mark };
  });

  const blocks = [0, 1, 2, 3].map((index) => {
    const block = box(0.86, 0.62, 0.86, index === 3 ? BLUE : "#b9c7f7", 0.1);
    scene.add(block);
    return block;
  });
  const links = [0, 1, 2].map(() => {
    const link = box(0.5, 0.14, 0.14, INK, 0.06);
    scene.add(link);
    return link;
  });

  let step = 0;
  let began: number | null = 0;

  function draw(now: number) {
    // What earlier steps left behind stays; only the chosen step moves.
    const past = (index: number) => (step > index ? 99 : step === index ? now : -1);
    const [write, sign, check, record] = [0, 1, 2, 3].map(past);

    rows.forEach((row, index) => {
      const grown = ease(write, 0.15 + index * 0.28, 0.5);
      row.scale.set(Math.max(grown, 0.001), 1, 1);
      row.position.x = -1.25 + (LINES[index] * grown) / 2;
      row.position.y = 0.16 + (1 - grown) * 0.5;
    });

    const pressed = ease(sign, 0.1, 0.7);
    const lifted = ease(sign, 1.15, 0.7);
    stamp.visible = step === 1 && lifted < 1;
    stamp.position.set(0.85 + lifted * 1.2, 0.36 + (1 - pressed) * 2.6 + lifted * 2.6, 1.3);
    stamp.scale.setScalar(Math.max(Math.min(ease(sign, 0, 0.3), 1 - ease(sign, 1.5, 0.35)), 0.001));
    seal.visible = sign > 0.8;

    calls.forEach(({ group, mark }, index) => {
      const turn = check - index * 1.5;
      const near = ease(turn, 0.1, 0.9);
      const refused = index === 1 ? ease(turn, 1.35, 0.7) : 0;
      group.visible = step === 2 && turn > 0;
      group.position.set(
        3.1 - near * (index ? 1.75 : 2.6) + refused * 0.75,
        1.6 - near * (index ? 0.45 : 0.98) + Math.sin(refused * Math.PI) * 0.2,
        index ? lineZ(3) + 0.1 : lineZ(1),
      );
      group.rotation.z = refused * -0.16;
      group.scale.setScalar(Math.max(ease(turn, 0, 0.3), 0.001));
      mark.visible = turn > 1;
      mark.scale.setScalar(Math.max(0.62 * pop(turn, 1, 0.4), 0.001));
    });

    const back = ease(record, 0, 0.7);
    sheet.position.z = -0.75 * back;
    blocks.forEach((block, index) => {
      const drop = ease(record, 0.35 + index * 0.35, 0.5);
      block.visible = drop > 0;
      block.position.set(-2.25 + index * 1.3, 0.31 + (1 - drop) * 1.6, 2.4);
      block.scale.setScalar(Math.max(drop, 0.001));
      if (index) {
        const joined = ease(record, 0.75 + index * 0.35, 0.3);
        links[index - 1].visible = joined > 0;
        links[index - 1].scale.x = Math.max(joined, 0.001);
        links[index - 1].position.set(-2.9 + index * 1.3, 0.31, 2.4);
      }
    });
  }

  return {
    ...set,
    go(next) {
      step = clamp(next, 0, 3);
      began = null;
    },
    update(seconds) {
      began ??= seconds;
      set.lean();
      draw(seconds - began);
    },
    rest() {
      draw(60);
    },
  };
}
