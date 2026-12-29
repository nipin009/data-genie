import type { Metadata } from "next";
import "@fontsource-variable/shantell-sans/full.css";
import "@fontsource-variable/jetbrains-mono";
import "./globals.css";

export const metadata: Metadata = {
  title: "Data Genie — ask your warehouse",
  description: "Ask questions about your data in plain English: see the SQL, the chart and the answer.",
};

// Paper is the default; the saved chalkboard theme is applied before first paint so there is no flash.
const themeScript = `try{var t=localStorage.getItem("dg.theme");if(t==="dark")document.documentElement.classList.add("dark")}catch(e){}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: themeScript }} /></head>
      <body>{children}</body>
    </html>
  );
}
