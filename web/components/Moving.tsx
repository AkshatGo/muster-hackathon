"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";

import type { Stage } from "@/scenes/kit";

/**
 * A 3D scene drawn in the page. The 3D code loads only when the scene comes near the window,
 * and it stops drawing when it is out of sight, paused, or the visitor asked for less motion.
 * Browsers without 3D show `instead`.
 */
export function Moving({
  make,
  label,
  playing = true,
  part = 0,
  instead,
}: {
  /** Must keep the same identity between renders: a new one rebuilds the scene. */
  make: () => Promise<Stage>;
  label: string;
  playing?: boolean;
  /** Which part of the scene to show, for scenes that have parts. */
  part?: number;
  instead: ReactNode;
}) {
  const holder = useRef<HTMLDivElement>(null);
  const refresh = useRef(() => {});
  const wanted = useRef({ playing, part });
  const [state, setState] = useState<"waiting" | "ready" | "failed">("waiting");

  useEffect(() => {
    wanted.current = { playing, part };
    refresh.current();
  }, [playing, part]);

  useEffect(() => {
    const element = holder.current;
    if (!element) return;
    let gone = false;
    let close = () => {};

    async function open(room: HTMLDivElement) {
      const [{ PCFShadowMap, WebGLRenderer }, stage] = await Promise.all([import("three"), make()]);
      if (gone) return;
      const renderer = new WebGLRenderer({ antialias: true, alpha: true });
      renderer.shadowMap.enabled = true;
      renderer.shadowMap.type = PCFShadowMap;
      const canvas = renderer.domElement;
      canvas.setAttribute("aria-hidden", "true");
      room.append(canvas);

      const calm = matchMedia("(prefers-reduced-motion: reduce)");
      let sharpness = Math.min(devicePixelRatio, 2);
      let clock = 0;
      let before = 0;
      let frame = 0;
      let inView = false;
      let slow = 0;
      let frames = 0;
      let part = -1;

      const draw = () => {
        if (calm.matches) stage.rest();
        else stage.update(clock);
        renderer.render(stage.scene, stage.camera);
      };
      const size = () => {
        const { clientWidth: width, clientHeight: height } = room;
        if (!width || !height) return;
        renderer.setPixelRatio(sharpness);
        renderer.setSize(width, height, false);
        stage.fit(width / height);
        draw();
      };
      const tick = (now: number) => {
        const passed = before ? now - before : 16;
        before = now;
        frames += 1;
        // After a gap, carry on from the same moment instead of jumping ahead.
        clock += Math.min(passed, 100) / 1000;
        draw();
        // A device that cannot keep up gets a softer picture, then shadows that update less often.
        slow = passed > 34 ? slow + 1 : Math.max(0, slow - 1);
        if (slow > 30 && (sharpness > 1 || renderer.shadowMap.autoUpdate)) {
          slow = 0;
          if (sharpness > 1) {
            sharpness = 1;
            size();
          } else {
            renderer.shadowMap.autoUpdate = false;
          }
        }
        if (frames % 3 === 0) renderer.shadowMap.needsUpdate = true;
        frame = requestAnimationFrame(tick);
      };
      const settle = () => {
        cancelAnimationFrame(frame);
        before = 0;
        if (part !== wanted.current.part) {
          part = wanted.current.part;
          stage.go?.(part);
        }
        if (calm.matches) draw();
        else if (wanted.current.playing && inView && !document.hidden)
          frame = requestAnimationFrame(tick);
      };
      refresh.current = settle;

      const point = (event: PointerEvent) => {
        if (event.pointerType !== "mouse") return;
        const at = room.getBoundingClientRect();
        stage.look(
          Math.max(-1, Math.min(1, ((event.clientX - at.left) / at.width) * 2 - 1)),
          Math.max(-1, Math.min(1, ((event.clientY - at.top) / at.height) * 2 - 1)),
        );
      };
      const resized = new ResizeObserver(size);
      const watched = new IntersectionObserver(([entry]) => {
        inView = entry.isIntersecting;
        settle();
      });
      resized.observe(room);
      watched.observe(room);
      settle();
      size();
      addEventListener("pointermove", point, { passive: true });
      document.addEventListener("visibilitychange", settle);
      calm.addEventListener("change", settle);
      const lost = () => setState("failed");
      canvas.addEventListener("webglcontextlost", lost);

      close = () => {
        cancelAnimationFrame(frame);
        refresh.current = () => {};
        resized.disconnect();
        watched.disconnect();
        removeEventListener("pointermove", point);
        document.removeEventListener("visibilitychange", settle);
        calm.removeEventListener("change", settle);
        canvas.removeEventListener("webglcontextlost", lost);
        renderer.dispose();
        renderer.forceContextLoss();
        canvas.remove();
      };
      setState("ready");
    }

    const near = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        near.disconnect();
        open(element).catch(() => {
          if (!gone) setState("failed");
        });
      },
      { rootMargin: "400px" },
    );
    near.observe(element);
    return () => {
      gone = true;
      near.disconnect();
      close();
    };
  }, [make]);

  if (state === "failed") return instead;
  return <div ref={holder} className={`moving ${state}`} role="img" aria-label={label} />;
}
