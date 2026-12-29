"use client";

import { useEffect, useRef, useState } from "react";

import { Moving } from "@/components/Moving";
import { Photo } from "@/components/Photo";

const STEPS = [
  {
    name: "Muster builds the plan",
    text: "It lists what is really owed from your own records, never from a message.",
  },
  {
    name: "A person signs it once",
    text: "One signature covers every line. Change a line and the signature breaks.",
  },
  {
    name: "Every call is checked",
    text: "Each refund, email or restock is compared with the plan before it runs.",
  },
  {
    name: "Every answer is written down",
    text: "Entries are chained together, so a changed or missing one shows.",
  },
];
const STAY = 4500;
const make = async () => (await import("@/scenes/plan")).plan();

/** The four steps, with a model that acts out the chosen one. It plays through once by itself. */
export function PlanSteps() {
  const [step, setStep] = useState(0);
  const [auto, setAuto] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    if (!list.current || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const seen = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        seen.disconnect();
        setAuto(true);
      },
      { threshold: 0.4 },
    );
    seen.observe(list.current);
    return () => seen.disconnect();
  }, []);

  useEffect(() => {
    if (!auto || step === STEPS.length - 1) return;
    const timer = setTimeout(() => setStep(step + 1), STAY);
    return () => clearTimeout(timer);
  }, [auto, step]);

  return (
    <>
      <div className="plan-scene">
        <Moving
          make={make}
          part={step}
          label={`A model of the plan. ${STEPS[step].name}.`}
          instead={
            <Photo
              name="fabric"
              alt="A shopper looking closely at a printed cloth on a market rail."
              sizes="(min-width: 960px) 42vw, 100vw"
            />
          }
        />
      </div>
      <div>
        <h2>How it works</h2>
        <ol ref={list}>
          {STEPS.map((item, index) => (
            <li key={item.name}>
              <button
                aria-current={index === step ? "step" : undefined}
                onClick={() => {
                  setAuto(false);
                  setStep(index);
                }}
              >
                <strong>{item.name}</strong>
                <span>{item.text}</span>
              </button>
            </li>
          ))}
        </ol>
      </div>
    </>
  );
}
