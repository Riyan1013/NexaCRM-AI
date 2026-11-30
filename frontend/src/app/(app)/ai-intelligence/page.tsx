import type { Metadata } from "next";
import { AiIntelligenceView } from "@/features/ai/ai-intelligence-view";

export const metadata: Metadata = { title: "AI Customer Intelligence" };

export default function AiIntelligencePage() {
  return <AiIntelligenceView />;
}
