import { Type } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { readTrustedContext, registerImprovementTools } from "./pi_tools_core.mjs";

export default function improvementToolsExtension(pi: ExtensionAPI) {
  registerImprovementTools(pi, readTrustedContext(process.env), Type);
}
