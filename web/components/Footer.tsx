import Link from "next/link";

export function Footer() {
  return (
    <footer className="foot">
      <p>
        Muster, built by TEAM007. Photos by{" "}
        <a href="https://unsplash.com/@equalstock">EqualStock on Unsplash</a>.
      </p>
      <nav aria-label="Footer">
        <Link href="/demo/">Demo</Link>
        <Link href="/sign-in/">Sign in</Link>
      </nav>
    </footer>
  );
}
