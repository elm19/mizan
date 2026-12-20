import type { Metadata } from "next";
import { Presenter } from "@/components/deck/Presenter";

export const metadata: Metadata = { title: "Mizan : fenêtre orateur" };

export default function Page() {
  return <Presenter />;
}
