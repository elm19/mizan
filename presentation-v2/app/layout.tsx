import type { Metadata } from "next";
import localFont from "next/font/local";
import "./globals.css";

const archivo = localFont({
  src: "./fonts/Archivo.woff2",
  variable: "--font-archivo",
  weight: "400 800",
  declarations: [{ prop: "font-stretch", value: "100% 125%" }],
});

export const metadata: Metadata = {
  title: "Mizan : soutenance de projet",
  description: "Mizan et Mizan Copilot, projet d'expertise IA513",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="fr" className={`${archivo.variable} antialiased`}>
      <body>{children}</body>
    </html>
  );
}
