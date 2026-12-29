import Link from "next/link";

export function Brand() {
  return (
    <Link className="brand" href="/">
      <svg viewBox="0 0 32 32" aria-hidden="true">
        <rect width="32" height="32" rx="7" />
        <path className="lines" d="M8 10h16M8 16h6" />
        <path className="tick" d="m12.5 21.5 4 4L25 16" />
      </svg>
      Muster
    </Link>
  );
}
