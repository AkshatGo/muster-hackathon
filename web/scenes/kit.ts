/** Shared pieces for the 3D scenes: colours, easing, soft-edged boxes and the answer badges. */
import {
  CanvasTexture,
  Color,
  DirectionalLight,
  HemisphereLight,
  Mesh,
  MeshStandardMaterial,
  PerspectiveCamera,
  PlaneGeometry,
  Scene,
  ShadowMaterial,
  Sprite,
  SpriteMaterial,
  SRGBColorSpace,
  Vector3,
} from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";

export const INK = "#111a3d";
export const BLUE = "#2440d6";
export const CARDBOARD = "#dfa069";
export const TINT = { ALLOW: "#1f9d5f", ASK: "#e58a00", BLOCK: "#d9334a" };
export type Answer = keyof typeof TINT;
export const answerOf = (verdict: string): Answer =>
  verdict in TINT ? (verdict as Answer) : "BLOCK";

/** A scene that draws any moment on request, so it can be paused, tested or shown as a still. */
export interface Stage {
  scene: Scene;
  camera: PerspectiveCamera;
  update(seconds: number): void;
  /** Draw the one moment that tells the story, for people who turned motion off. */
  rest(): void;
  /** Move to another part of the story, for scenes that have parts. */
  go?(part: number): void;
  fit(aspect: number): void;
  /** The pointer, from -1 to 1 across and down the scene. */
  look(x: number, y: number): void;
}

export const clamp = (value: number, low = 0, high = 1) => Math.min(high, Math.max(low, value));
/** How far `now` is through a stretch of time, eased at both ends. */
export function ease(now: number, start: number, length: number): number {
  const t = clamp((now - start) / length);
  return t * t * (3 - 2 * t);
}
/** Like `ease`, but it overshoots a little and settles. */
export function pop(now: number, start: number, length: number): number {
  const t = clamp((now - start) / length) - 1;
  return 1 + 2.4 * t ** 3 + 1.4 * t ** 2;
}

export function box(
  width: number,
  height: number,
  depth: number,
  color: string,
  radius = 0.06,
): Mesh<RoundedBoxGeometry, MeshStandardMaterial> {
  const mesh = new Mesh(
    new RoundedBoxGeometry(width, height, depth, 3, radius),
    new MeshStandardMaterial({ color, roughness: 0.72 }),
  );
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

/** Corrugated board: faint flutes and specks, so a carton does not look like plastic. */
export function board(): CanvasTexture {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 256;
  const pen = canvas.getContext("2d");
  if (pen) {
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, 256, 256);
    for (let x = 0; x < 256; x += 4) {
      pen.fillStyle = `rgba(110, 60, 20, ${x % 8 ? 0.05 : 0.015})`;
      pen.fillRect(x, 0, 2, 256);
    }
    for (let index = 0; index < 900; index++) {
      // A fixed scatter, so every visit draws the same carton.
      const x = (index * 97.13) % 256;
      const y = (index * index * 0.731) % 256;
      pen.fillStyle = index % 3 ? "rgba(90, 45, 10, 0.12)" : "rgba(255, 255, 255, 0.5)";
      pen.fillRect(x, y, 1 + (index % 4), 1);
    }
  }
  const map = new CanvasTexture(canvas);
  map.colorSpace = SRGBColorSpace;
  map.anisotropy = 4;
  return map;
}

const MARKS: Record<Answer, [number, number][][]> = {
  ALLOW: [
    [
      [38, 66],
      [57, 85],
      [92, 46],
    ],
  ],
  ASK: [
    [
      [64, 34],
      [64, 72],
    ],
    [
      [64, 93],
      [64, 93.5],
    ],
  ],
  BLOCK: [
    [
      [44, 44],
      [84, 84],
    ],
    [
      [84, 44],
      [44, 84],
    ],
  ],
};

/** The same tick, exclamation mark and cross as the page uses, always turned to the viewer. */
export function badge(answer: Answer, size = 1): Sprite {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const pen = canvas.getContext("2d");
  if (pen) {
    pen.fillStyle = "#fff";
    pen.arc(64, 64, 62, 0, Math.PI * 2);
    pen.fill();
    pen.beginPath();
    pen.fillStyle = TINT[answer];
    pen.arc(64, 64, 54, 0, Math.PI * 2);
    pen.fill();
    pen.strokeStyle = "#fff";
    pen.lineWidth = 13;
    pen.lineCap = pen.lineJoin = "round";
    pen.beginPath();
    for (const line of MARKS[answer]) {
      line.forEach(([x, y], index) => (index ? pen.lineTo(x, y) : pen.moveTo(x, y)));
    }
    pen.stroke();
  }
  const map = new CanvasTexture(canvas);
  map.colorSpace = SRGBColorSpace;
  const sprite = new Sprite(new SpriteMaterial({ map, depthTest: false }));
  sprite.renderOrder = 10;
  sprite.scale.setScalar(size);
  return sprite;
}

/** An empty stage: soft daylight, a floor that only shows shadows, and a camera that leans. */
export function stage(from: Vector3, target: Vector3, width: number, height: number) {
  const scene = new Scene();
  scene.add(new HemisphereLight(new Color("#ffffff"), new Color("#b9c6ee"), 1.95));
  const sun = new DirectionalLight(new Color("#fffaf2"), 1.75);
  sun.position.set(-5, 11, 7);
  sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024);
  sun.shadow.radius = 5;
  sun.shadow.normalBias = 0.03;
  Object.assign(sun.shadow.camera, { left: -11, right: 11, top: 9, bottom: -9, far: 32 });
  scene.add(sun);

  const floor = new Mesh(
    new PlaneGeometry(60, 40),
    new ShadowMaterial({ color: new Color("#17278f"), opacity: 0.24 }),
  );
  floor.rotation.x = -Math.PI / 2;
  floor.receiveShadow = true;
  scene.add(floor);

  const camera = new PerspectiveCamera(24, 1, 1, 80);
  const direction = from.clone().sub(target).normalize();
  let distance = 20;
  let [leanX, leanY, wantX, wantY] = [0, 0, 0, 0];
  const place = () => {
    camera.position
      .copy(direction)
      .multiplyScalar(distance)
      .add(target)
      .add(new Vector3(leanX * distance * 0.05, -leanY * distance * 0.03, 0));
    camera.lookAt(target);
  };
  return {
    scene,
    camera,
    /** Stand back far enough for `width` by `height` of the scene to be in view. */
    fit(aspect: number) {
      camera.aspect = aspect;
      const half = Math.tan((camera.fov * Math.PI) / 360);
      distance = Math.max(height / 2 / half, width / 2 / half / aspect);
      camera.updateProjectionMatrix();
      place();
    },
    look(x: number, y: number) {
      [wantX, wantY] = [x, y];
    },
    lean() {
      leanX += (wantX - leanX) * 0.05;
      leanY += (wantY - leanY) * 0.05;
      place();
    },
  };
}
