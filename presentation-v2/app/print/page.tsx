import type { Metadata } from "next";
import { PrintDeck } from "@/components/deck/PrintDeck";

export const metadata: Metadata = { title: "Mizan : version imprimable" };

export default function Page() {
  return <PrintDeck />;
}
