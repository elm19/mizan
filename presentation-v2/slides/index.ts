import type { SlideDef } from "@/lib/types";
import { agentResults } from "./agent-results";
import { agentTraining } from "./agent-training";
import { agents } from "./agents";
import { buyerCorrections } from "./buyer-corrections";
import { caseStudy } from "./case-study";
import { conclusion } from "./conclusion";
import { copilotPrinciple } from "./copilot-principle";
import { costsAndDelays } from "./costs-and-delays";
import { cover } from "./cover";
import { decisionToOrder } from "./decision-to-order";
import { finalTestSlide } from "./final-test";
import { forecast } from "./forecast";
import { fourMethods } from "./four-methods";
import { historyMethod } from "./history-method";
import { historyOrForecast } from "./history-or-forecast";
import { minMaxLevels } from "./min-max-levels";
import { preparedViews } from "./prepared-views";
import { realProgress } from "./real-progress";
import { sqlSecurity } from "./sql-security";
import { twoDifficulties } from "./two-difficulties";
import { twoModules } from "./two-modules";
import { unanimousAttempts } from "./unanimous-attempts";
import { whenAgents } from "./when-agents";

/** The running order. Move, add or remove a line: numbering and progress follow. */
export const slides: SlideDef[] = [
  cover,
  twoDifficulties,
  caseStudy,
  twoModules,

  // Mizan (Walid): the two methods that calculate a Min and a Max
  fourMethods,
  minMaxLevels,
  historyMethod,
  forecast,
  historyOrForecast,
  costsAndDelays,

  // Mizan: the agents
  agents,
  agentTraining,
  decisionToOrder,

  // Mizan: results
  agentResults,
  realProgress,
  whenAgents,

  // Mizan Copilot (Marc)
  copilotPrinciple,
  preparedViews,
  sqlSecurity,
  finalTestSlide,
  unanimousAttempts, // can be left out if time is short
  buyerCorrections,

  conclusion,
];
