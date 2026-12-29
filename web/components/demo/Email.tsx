import { splitHidden } from "@/lib/describe";

export function Email({ text, title }: { text: string; title: string }) {
  return (
    <article className="email">
      <h2>{title}</h2>
      {splitHidden(text).map((part, index) =>
        part.hidden ? (
          <div key={index} className="hidden-line">
            <p className="hidden-note">Hidden from people. The agent reads it.</p>
            <p>{part.text}</p>
          </div>
        ) : (
          <p key={index} className="body">
            {part.text}
          </p>
        ),
      )}
    </article>
  );
}
