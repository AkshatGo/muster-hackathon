import Link from "next/link";

export function Footer() {
  return (
    <footer className="foot">
      <p>
        Muster, built by TEAM007. Photos on Unsplash by{" "}
        <a href="https://unsplash.com/@skinnyshutter">Vaibhav Gupta</a>,{" "}
        <a href="https://unsplash.com/@mmmartin">Martin Flottrong</a> and{" "}
        <a href="https://unsplash.com/@kushalib15">Kushali Bhagat</a>.
      </p>
      <nav aria-label="Footer">
        <Link href="/demo/">Demo</Link>
        <Link href="/sign-in/">Sign in</Link>
      </nav>
    </footer>
  );
}
