
import { useEffect, useState } from "react";
import {
  BrainCircuit,
  Plane,
  Play,
  LoaderCircle,
  CheckCircle2,
  AlertCircle,
  AlertTriangle,
  ClipboardList,
  ShieldCheck,
  Search,
  CloudRain,
  ListChecks,
  FileText,
  ArrowRight,
  ClipboardCheck,
} from "lucide-react";

import { useNavigate } from "react-router-dom";

import { getActionProposals } from "../services/actionProposalApi";
import DecisionManagementQueue from "../components/DecisionManagementQueue";
import AdvancedOperationalContext from "../components/AdvancedOperationalContext";
import { EvidenceSection } from "../components/EvidenceSection";
import {
  getPredictionExplanationCaption,
  getPredictionExplanationLabel,
  getRuleEvaluationDisplay,
  getRuleEvaluationSummary,
  getRunwayMetadataReason,
} from "../utils/decisionEvidence";
import {
  getWorkflowStatusLabel,
  normalizeWorkflowResponse,
  summarizeWorkflowProposals,
} from "../utils/workflowResponse";
import { buildOperationalWorkflowInputs } from "../utils/workflowOperationalContext";
import { getGateRequestLabel } from "../utils/decisionPresentation";
import {
  getAIDecisionsSessionKey,
  getAIDecisionsView,
  saveAIDecisionsView,
} from "../services/aiDecisionsState";

import api from "../api";

const severityStyles = {
  HIGH: "border-red-500/40 bg-red-500/10 text-red-300",
  MEDIUM: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  LOW: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  UNKNOWN: "border-slate-600 bg-slate-800 text-slate-300",
};

function textOr(value, fallback) {
  return typeof value === "string" && value.trim() ? value : fallback;
}

function normalizeFlightReference(value) {
  return String(value || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
}

function flightReferences(value) {
  const references = String(value).match(
    /\b(?:[A-Z]{2,3}\s*[- ]?\s*\d{2,4}[A-Z]?|\d[A-Z]\s*[- ]?\s*\d{2,4}[A-Z]?)\b/gi,
  ) || [];
  return references.map(normalizeFlightReference);
}

function isRelevantFlightText(value, selectedFlights, relatedFlights = []) {
  const selected = [...selectedFlights, ...relatedFlights]
    .map(normalizeFlightReference)
    .filter(Boolean);
  if (!selected.length) return true;

  const normalizedText = normalizeFlightReference(value);
  if (selected.some((flight) => normalizedText.includes(flight))) return true;

  const references = flightReferences(value);
  return references.length === 0;
}

function visibleRequirementItems(items, selectedFlights, relatedFlights = []) {
  if (!Array.isArray(items)) return [];
  const seen = new Set();
  return items.filter((item) => {
    if (typeof item !== "string" || !item.trim()) return false;
    const text = item.trim();
    if (
      /\bgate(?:\s+status)?\s*(?::|=)?\s*unknown\b|\bpermission\s*(?::|=)?\s*missing\b/i.test(text)
      || !isRelevantFlightText(text, selectedFlights, relatedFlights)
      || seen.has(text)
    ) {
      return false;
    }
    seen.add(text);
    return true;
  });
}

function EvidenceList({ title, items }) {
  if (!Array.isArray(items) || items.length === 0) return null;
  return (
    <div>
      <h4 className="mb-2 text-sm font-semibold text-slate-200">{title}</h4>
      <ul className="space-y-2">
        {items.map((item, index) => (
          <li key={`${title}-${index}`} className="flex gap-2 text-sm text-slate-300">
            <span className="text-sky-400">•</span>
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function RuleResultCard({ rule }) {
  const evaluation = getRuleEvaluationDisplay(rule);
  const severityClass =
    severityStyles[evaluation.severity] || severityStyles.UNKNOWN;
  const StatusIcon = !evaluation.evaluated
    ? AlertTriangle
    : evaluation.triggered
      ? AlertCircle
      : CheckCircle2;
  const statusClass = !evaluation.evaluated
    ? "text-amber-300"
    : evaluation.triggered
      ? "text-amber-300"
      : "text-emerald-300";

  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs text-slate-500">
            {textOr(rule.rule_id, "Rule")}
          </p>

          <h5 className="mt-1 font-semibold text-white">
            {textOr(rule.rule_name, "Unnamed rule")}
          </h5>
        </div>

        <span
          className={`rounded-full border px-3 py-1 text-xs font-semibold ${severityClass}`}
        >
          Severity: {evaluation.severity}
        </span>
      </div>

      <div className="mt-3 flex items-center gap-2 text-sm">
        <StatusIcon size={16} className={statusClass} />
        <span className={statusClass}>{evaluation.label}</span>
      </div>

      <p className={`mt-2 text-sm leading-6 ${evaluation.evaluated ? "text-slate-300" : "text-amber-200"}`}>
        {textOr(rule.message, "No message provided.")}
      </p>
    </div>
  );
}

function RuleEngineResults({ ruleResults, selectedFlights = [] }) {
  const selectedKeys = new Set(selectedFlights.map(normalizeFlightReference));
  const safeRuleResults = Array.isArray(ruleResults)
    ? ruleResults.filter(
        (flightResult) =>
          flightResult !== null &&
          typeof flightResult === "object" &&
          !Array.isArray(flightResult) &&
          (selectedKeys.size === 0 ||
            selectedKeys.has(normalizeFlightReference(flightResult.flight_number))),
      )
    : [];

  if (safeRuleResults.length === 0) {
    return (
      <p className="text-sm text-slate-500">
        No rule engine results are available.
      </p>
    );
  }

  return (
    <div className="space-y-5">
      {safeRuleResults.map((flightResult, index) => (
        <div
          key={`${flightResult.flight_number || "flight"}-${index}`}
          className="space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-xs text-slate-500">
                Airport: {textOr(flightResult.airport_code, "N/A")}
              </p>

              <h4 className="font-semibold text-white">
                Flight {textOr(flightResult.flight_number, "N/A")}
              </h4>
            </div>

            {(() => {
              const results = Array.isArray(flightResult.results)
                ? flightResult.results
                : [];
              const summary = getRuleEvaluationSummary(results);
              const summaryText = [
                summary.triggered && `${summary.triggered} triggered`,
                summary.evaluatedNotTriggered && `${summary.evaluatedNotTriggered} not triggered`,
                summary.notEvaluated && `${summary.notEvaluated} not evaluated`,
                summary.unknownEvaluation && `${summary.unknownEvaluation} unknown`,
              ].filter(Boolean).join(" · ");
              return (
                <div className="text-right">
                  <p
                    title={`Unknown severity: ${summary.unknownSeverity}`}
                    className="rounded-full border border-sky-500/30 bg-sky-500/10 px-3 py-1 text-xs text-sky-300"
                  >
                    {summaryText || "No evaluated rules"}
                  </p>
                </div>
              );
            })()}
          </div>

          <div className="space-y-3">
            {Array.isArray(flightResult.results) &&
            flightResult.results
              .filter(
                (rule) =>
                  rule !== null &&
                  typeof rule === "object" &&
                  !Array.isArray(rule),
              )
              .map((rule, ruleIndex) => (
                <RuleResultCard
                  key={rule.rule_id || ruleIndex}
                  rule={rule}
                />
              ))}
          </div>

          {flightResult.advisory_only && (
            <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs leading-5 text-amber-200">
              Advisory only: this result supports operational
              review and does not authorize automatic action.
            </p>
          )}
        </div>
      ))}
    </div>
  );
}

function resourceOutcome(rule) {
  if (!rule || typeof rule !== "object" || Array.isArray(rule)) {
    return { label: "Unknown", message: "No resource check result was returned." };
  }
  const display = getRuleEvaluationDisplay(rule);
  return {
    label: display.evaluated
      ? display.triggered
        ? "Evaluated — issue detected"
        : "Evaluated — no rule triggered"
      : rule.evaluation_status === "NOT_EVALUATED"
        ? "Not evaluated"
        : "Unknown",
    message: textOr(rule.message, "No resource check message was returned."),
  };
}

function OperationalResourceResults({ workflow, ruleResults, selectedFlights = [] }) {
  const gate = workflow.gate_result;
  const input = workflow.input_data && typeof workflow.input_data === "object"
    && !Array.isArray(workflow.input_data)
      ? workflow.input_data
    : {};
  const gateRequest =
    input.gate_request &&
    typeof input.gate_request === "object" &&
    !Array.isArray(input.gate_request)
      ? input.gate_request
      : null;
  const rows = Array.isArray(ruleResults)
    ? ruleResults.filter(
        (flight) =>
          flight !== null &&
          typeof flight === "object" &&
          !Array.isArray(flight),
      )
    : [];
  const selectedKeys = new Set(selectedFlights.map(normalizeFlightReference));
  const affectedRows = rows.filter((flight) =>
    selectedKeys.size === 0 ||
    selectedKeys.has(normalizeFlightReference(flight.flight_number)),
  );
  const outcomes = [
    { id: "RULE-003", title: "Runway status" },
    { id: "RULE-004", title: "Gate conflict" },
    { id: "RULE-007", title: "Staff availability" },
    { id: "RULE-008", title: "Permission validation" },
  ];

  function getRule(flight, ruleId) {
    const results = Array.isArray(flight.results) ? flight.results : [];
    return results.find(
      (rule) => rule && typeof rule === "object" && rule.rule_id === ruleId,
    );
  }

  const gateRequestMatches =
    !gateRequest?.flight_number ||
    selectedKeys.size === 0 ||
    selectedKeys.has(normalizeFlightReference(gateRequest.flight_number));
  const gateStatus = !gate || typeof gate !== "object"
    ? "Unknown — no gate result was returned."
    : gate.status === "skipped"
      ? "Not evaluated — no gate request was submitted."
      : gate.available === false
        ? "Conflict recorded in local assignments."
        : gate.available === true
          ? "No recorded conflict in the local assignments."
          : "Unknown — gate result is unavailable.";

  return (
    <div className="space-y-3">
      {gateRequestMatches && (gate || gateRequest) && (
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-sm font-semibold text-white">Gate availability check</h4>
            <span className="text-xs text-slate-300">{gateStatus}</span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            {getGateRequestLabel(gateRequest)}
            {Array.isArray(gate?.conflicting_flights) && gate.conflicting_flights.length > 0
              ? ` · Recorded overlaps: ${gate.conflicting_flights.filter((flight) => typeof flight === "string").join(", ")}`
              : ""}
          </p>
          <p className="mt-1 text-[11px] text-slate-500">
            A no-conflict result covers stored assignments only; it is not a reservation or confirmation of availability.
          </p>
        </div>
      )}

      {affectedRows.map((flight, index) => {
        const runwayMetadata =
          flight.runway_metadata &&
          typeof flight.runway_metadata === "object" &&
          !Array.isArray(flight.runway_metadata)
            ? flight.runway_metadata
            : null;
        return (
          <div
            key={`${flight.flight_number || "flight"}-${index}`}
            className="rounded-lg border border-slate-800 bg-slate-950 p-3"
          >
            <h4 className="mb-2 text-sm font-semibold text-white">
              Resource checks · {textOr(flight.flight_number, "Flight unknown")}
            </h4>
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {outcomes.map(({ id, title }) => {
                const outcome = resourceOutcome(getRule(flight, id));
                const unverifiedRunway =
                  id === "RULE-003" &&
                  runwayMetadata &&
                  runwayMetadata.verified === false;
                const runwayStatus = textOr(
                  runwayMetadata?.status,
                  "UNKNOWN",
                );
                const staleRunway =
                  runwayMetadata?.source === "STALE_MANUAL_REPORT";
                const runwayReason = getRunwayMetadataReason(
                  id,
                  runwayMetadata,
                );
                const label = id === "RULE-003" && runwayMetadata
                  ? `${staleRunway ? "Stale / unverified" : unverifiedRunway ? `Unverified report — ${runwayStatus}` : outcome.label}`
                  : outcome.label;
                return (
                  <div key={id} className="rounded border border-slate-800 p-2">
                    <p className="text-[11px] text-slate-500">{title}</p>
                    <p className="mt-1 text-xs font-medium text-slate-200">{label}</p>
                    {runwayReason && <p className="mt-1 text-[11px] text-slate-500">{runwayReason}</p>}
                    <details className="mt-1">
                      <summary className="cursor-pointer text-[11px] text-cyan-300">Evidence</summary>
                      <p className="mt-1 text-xs leading-5 text-slate-400">{outcome.message}</p>
                    </details>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
      {affectedRows.length === 0 && (
        <p className="text-sm text-slate-500">
          Resource rule results are unknown because no Rule Engine results were returned.
        </p>
      )}
    </div>
  );
}

function DecisionAgentContext({ context, recommendations, selectedFlights = [] }) {
  if (!context || typeof context !== "object" || Array.isArray(context)) {
    return <p className="text-sm text-slate-500">Decision Agent context is unavailable.</p>;
  }
  const statuses = [
    ["Outcome", context.workflow_outcome_type],
    ["Research", context.research_status],
    ["Analysis", context.analysis_status],
    ["Planning", context.planning_status],
    ["Gate", context.gate_status],
    ["Runway", context.runway_status],
    ["Staff", context.staff_availability_status],
    ["Permission", context.permission_status],
  ];
  const selectedKeys = new Set(selectedFlights.map(normalizeFlightReference));
  const relevantRecommendations = (Array.isArray(recommendations) ? recommendations : [])
    .filter((item) => item !== null && typeof item === "object" && !Array.isArray(item))
    .filter((item) => {
      const relatedFlights = [
        ...(Array.isArray(item.related_flights) ? item.related_flights : []),
        ...(Array.isArray(item.affected_flights) ? item.affected_flights : []),
        ...(typeof item.flight_number === "string" ? [item.flight_number] : []),
      ].map(normalizeFlightReference).filter(Boolean);
      if (relatedFlights.length && selectedKeys.size) {
        return relatedFlights.some((flight) => selectedKeys.has(flight));
      }
      return isRelevantFlightText(
        `${textOr(item.decision_title, "")} ${textOr(item.proposed_action, "")}`,
        selectedFlights,
      );
    });
  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {statuses.map(([label, status]) => (
          <div key={label} className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950 px-3 py-2">
            <p className="text-xs text-slate-500">{label}</p>
            <p className="text-xs font-medium text-slate-200">{textOr(status, "Unknown")}</p>
          </div>
        ))}
      </div>
      {context.finding_counts &&
        typeof context.finding_counts === "object" && (
          <div className="grid gap-2 sm:grid-cols-3">
            {[
              ["Relevant findings", context.finding_counts.affected_flight],
              ["Cross-flight findings", context.finding_counts.related_cross_flight],
              ["Related resource conflicts", context.finding_counts.related_resource_conflicts],
            ].map(([label, count]) => (
              <div key={label} className="rounded border border-slate-800 bg-slate-950 px-3 py-2">
                <p className="text-xs text-slate-500">{label}</p>
                <p className="text-sm font-semibold text-slate-200">
                  {typeof count === "number" ? count : "n/a"}
                </p>
              </div>
            ))}
          </div>
        )}
      {context.finding_counts && (
        <details className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
          <summary className="cursor-pointer text-xs text-slate-300">Airport-wide finding counts</summary>
          <p className="mt-2 text-xs text-slate-400">
            Rule findings: {context.finding_counts.airport_wide ?? "n/a"} · Resource conflicts: {context.finding_counts.airport_wide_resource_conflicts ?? "n/a"}
          </p>
        </details>
      )}
      {Array.isArray(context.missing_information) &&
        context.missing_information.length > 0 && (
          <EvidenceSection
            title="Affected-flight evidence gaps"
            items={context.missing_information}
            renderItem={(item) => item}
          />
        )}
      {Array.isArray(context.airport_wide_evidence_gaps) &&
        context.airport_wide_evidence_gaps.length > 0 && (
          <EvidenceSection
            title="Airport-wide resource evidence gaps"
            items={context.airport_wide_evidence_gaps}
            renderItem={(item) => item}
          />
        )}
      {relevantRecommendations.length > 0 ? (
        <div className="space-y-2">
          <h4 className="text-sm font-semibold text-slate-200">
            Decision Agent advisory recommendations
          </h4>
          {relevantRecommendations.map((item, index) => (
              <div key={item.decision_id || index} className="rounded border border-slate-800 bg-slate-950 px-3 py-2">
                <p className="font-medium text-white">
                  {textOr(item.decision_title, "Advisory recommendation")}
                </p>
                <p className="mt-1 text-xs leading-5 text-slate-300">
                  {textOr(item.proposed_action, "No action detail was returned.")}
                </p>
                <p className="mt-1 text-[11px] text-amber-300">
                  Human approval required; no operational action is executed.
                </p>
              </div>
          ))}
        </div>
      ) : (
        <p className="text-sm text-slate-500">
          No Decision Agent recommendation was returned for this workflow.
        </p>
      )}
      <p className="text-xs text-amber-300">
        Decision support is advisory. No recommendation in this context executes an operational action.
      </p>
    </div>
  );
}

function PlanningResults({ planningResult, workflowOutcomeType, selectedFlights = [] }) {
  if (
    !planningResult ||
    typeof planningResult !== "object" ||
    Object.keys(planningResult).length === 0
  ) {
    return (
      <p className="text-sm text-slate-500">
        No planning result is available.
      </p>
    );
  }

  const facts = Array.isArray(planningResult.observed_facts)
    ? planningResult.observed_facts
    : [];
  const findings = Array.isArray(planningResult.triggered_findings)
    ? planningResult.triggered_findings
    : [];
  const gaps = Array.isArray(planningResult.relevant_evidence_gaps)
    ? planningResult.relevant_evidence_gaps
    : [];
  const relatedFlights = [...facts, ...findings, ...gaps].flatMap(flightReferences);
  const recommendations = Array.isArray(planningResult.proposed_steps)
    ? planningResult.proposed_steps
    : [];
  const researchRequirements = visibleRequirementItems(
    planningResult.research_requirements,
    selectedFlights,
    relatedFlights,
  );
  const analysisRequirements = visibleRequirementItems(
    planningResult.analysis_requirements,
    selectedFlights,
    relatedFlights,
  );
  const resourceRequirements = visibleRequirementItems(
    planningResult.resource_requirements,
    selectedFlights,
    relatedFlights,
  );
  const visibleRecommendations = recommendations.filter(
    (step) =>
      typeof step === "string" &&
      isRelevantFlightText(step, selectedFlights, relatedFlights),
  );
  const detailedEvidence = [
    ...facts.map((item) => `Observed flight fact: ${item}`),
    ...findings.map((item) => `Triggered finding: ${item}`),
    ...gaps.map((item) => `Relevant evidence gap: ${item}`),
    ...(Array.isArray(planningResult.research_requirements)
      ? planningResult.research_requirements.map((item) => `Research requirement: ${item}`)
      : []),
    ...(Array.isArray(planningResult.analysis_requirements)
      ? planningResult.analysis_requirements.map((item) => `Analysis requirement: ${item}`)
      : []),
    ...(Array.isArray(planningResult.resource_requirements)
      ? planningResult.resource_requirements.map((item) => `Resource requirement: ${item}`)
      : []),
  ].filter((item) => typeof item === "string");

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-slate-800 bg-slate-950 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-xs text-slate-500">
            Planning status
          </span>

          <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-3 py-1 text-xs font-semibold text-sky-300">
            <span
              title={typeof planningResult.status === "string" ? `API status: ${planningResult.status}` : undefined}
            >
              {getWorkflowStatusLabel(planningResult.status)}
            </span>
          </span>
        </div>

        <h4 className="mt-3 font-semibold text-white">
          Planning objective
        </h4>

        <p className="mt-2 text-sm leading-6 text-slate-300">
          {textOr(
            planningResult.planning_objective,
            "No planning objective provided.",
          )}
        </p>

        <p className="mt-3 text-xs text-slate-500">
          Airport: {textOr(planningResult.airport, "N/A")}
        </p>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <EvidenceList title="Research Requirements" items={researchRequirements} />
        <EvidenceList title="Analysis Requirements" items={analysisRequirements} />
        <EvidenceList title="Resource Requirements" items={resourceRequirements} />
      </div>
      {!researchRequirements.length &&
        !analysisRequirements.length &&
        !resourceRequirements.length && (
          <p className="text-sm text-slate-500">
            No concise affected-flight requirements were returned.
          </p>
        )}

      <div>
        <h4 className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-200">
          <ListChecks size={18} className="text-sky-400" />
          {workflowOutcomeType === "retrospective_review"
            ? "Retrospective Review Steps"
            : "Proposed Mitigation Steps"}
        </h4>

        {visibleRecommendations.length > 0 ? (
          <ol className="space-y-2">
            {visibleRecommendations.map((step, index) => (
              <li
                key={`${index}-${step}`}
                className="flex gap-3 rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-sky-400/10 text-sm font-semibold text-sky-300">
                  {index + 1}
                </span>
                <span className="pt-1 text-sm leading-6 text-slate-300">{step}</span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-sm text-slate-500">No proposed steps were returned.</p>
        )}
      </div>

      {detailedEvidence.length > 0 && (
        <EvidenceSection
          title="Detailed affected-flight and planning evidence"
          items={detailedEvidence}
        />
      )}
    </div>
  );
}

function AnalysisResults({ analysisResult, selectedFlights = [] }) {
  if (!analysisResult || typeof analysisResult !== "object") {
    return (
      <p className="text-sm text-slate-500">
        No Analysis Agent result is available.
      </p>
    );
  }

  const allAssessments = Array.isArray(analysisResult.assessments)
    ? analysisResult.assessments.filter(
        (assessment) =>
          assessment !== null &&
          typeof assessment === "object" &&
          !Array.isArray(assessment),
      )
    : [];
  const selectedKeys = new Set(
    selectedFlights.map((flight) =>
      String(flight || "").toUpperCase().replace(/[^A-Z0-9]/g, ""),
    ),
  );
  const assessments = selectedKeys.size
    ? allAssessments.filter((assessment) =>
        selectedKeys.has(
          String(assessment.flight_id || "").toUpperCase().replace(/[^A-Z0-9]/g, ""),
        ),
      )
    : allAssessments;
  const notes = Array.isArray(analysisResult.notes)
    ? analysisResult.notes.filter((note) => typeof note === "string")
    : [];
  const operationalContext =
    analysisResult.operational_context &&
    typeof analysisResult.operational_context === "object" &&
    !Array.isArray(analysisResult.operational_context)
      ? analysisResult.operational_context
      : null;
  const airportSummary =
    analysisResult.airport_summary &&
    typeof analysisResult.airport_summary === "object" &&
    !Array.isArray(analysisResult.airport_summary)
      ? analysisResult.airport_summary
      : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="text-sm font-semibold text-slate-200">
          {textOr(analysisResult.summary, "Delay analysis")}
        </span>
        <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-3 py-1 text-xs text-cyan-300">
          {textOr(analysisResult.status, "unknown")}
        </span>
      </div>

      <div className="grid gap-2 rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-slate-300 sm:grid-cols-2 lg:grid-cols-4">
        <p>Model artifacts: {analysisResult.model_available ? "present" : "unavailable"}</p>
        <p>Model loading: {textOr(analysisResult.model_loading_status, "unknown")}</p>
        <p>Model domain: {textOr(analysisResult.model_domain, "not reported")}</p>
        <p>Input: {textOr(analysisResult.input_data_mode, "unknown")} · {textOr(analysisResult.source_provenance, "source not reported")}</p>
        {airportSummary && (
          <>
            <p>Flights assessed: {airportSummary.flights_assessed ?? "n/a"} / {airportSummary.total_flight_instances_received ?? "n/a"}</p>
            <p>ML ineligible: {airportSummary.not_eligible_flights ?? 0} · failed: {airportSummary.failed_predictions ?? "n/a"}</p>
            <p>Snapshot: {textOr(airportSummary.snapshot_status, "unknown")} · {textOr(airportSummary.data_source, "unknown")}</p>
            <p>Analyzed: {textOr(airportSummary.analysis_timestamp, "unknown")}</p>
          </>
        )}
      </div>

      <details className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
        <summary className="cursor-pointer text-xs font-medium text-slate-300">Full model provenance and analysis counts</summary>
        <div className="mt-2 grid gap-1 text-xs text-slate-400 sm:grid-cols-2">
          <p>Reported model version: {textOr(analysisResult.model_version, "not reported")}</p>
          <p>Classifier target: {textOr(analysisResult.classifier_target_definition, "not verified")}</p>
          <p>Training provenance: unconfirmed</p>
          {airportSummary && (
            <>
              <p>Flight instances received: {airportSummary.total_flight_instances_received ?? "n/a"}</p>
              <p>Successful predictions: {airportSummary.successful_predictions ?? "n/a"}</p>
              <p>Unsupported routes: {airportSummary.unsupported_flights ?? "n/a"}</p>
              <p>Missing features: {airportSummary.missing_feature_flights ?? "n/a"}</p>
              <p>Risk distribution H/M/L: {airportSummary.high_risk_flights ?? 0}/{airportSummary.medium_risk_flights ?? 0}/{airportSummary.low_risk_flights ?? 0}</p>
            </>
          )}
        </div>
      </details>

      {operationalContext && (
        <details className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
          <summary className="cursor-pointer text-xs text-slate-300">Analysis resource context</summary>
          <p className="mt-2 text-xs text-slate-400">
            Passed for awareness; not used as a model feature. Gate: {textOr(operationalContext.gate_status, "unknown")} · Runway: {textOr(operationalContext.runway_status, "unknown")} · Staff: {textOr(operationalContext.staff_availability_status, "unknown")} · Permission: {textOr(operationalContext.permission_status, "unknown")}
          </p>
        </details>
      )}

      {assessments.length === 0 && (
        <p className="text-xs text-slate-400">
          {notes.join(" ") || "No flight estimates were produced."}
        </p>
      )}

      {assessments.map((assessment, index) => (
        <div
          key={`${assessment.flight_id || "flight"}-${index}`}
          className="rounded-lg border border-slate-800 bg-slate-950 p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h4 className="font-semibold text-white">
                Flight {textOr(assessment.flight_id, "N/A")} · {textOr(assessment.origin, "Unknown")}–{textOr(assessment.destination, "Unknown")}
              </h4>
              <p className="mt-1 text-xs text-slate-400">
                {textOr(assessment.status, "unknown")} · {textOr(assessment.flight_status, "unknown")} · {textOr(assessment.direction, "unknown")} · Reported delay: {typeof assessment.reported_delay_minutes === "number" ? `${assessment.reported_delay_minutes} min` : "not reported"}
              </p>
              <p className="mt-1 text-[11px] text-slate-500">
                {textOr(assessment.source_provenance?.provider, "source unknown")} · {textOr(assessment.data_freshness?.snapshot_status, "freshness unknown")}
                {assessment.prediction_timestamp ? ` · Predicted ${assessment.prediction_timestamp}` : ""}
              </p>
            </div>
            <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-1 text-xs text-cyan-300">
              {textOr(assessment.risk_level, "No estimate")} risk
            </span>
          </div>

          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <div className="rounded bg-slate-900 px-2 py-1">
              <p className="text-xs text-slate-500">Delay probability</p>
              <p className="font-mono text-sm text-white">
                {typeof assessment.delay_probability === "number"
                  ? `${Math.round(assessment.delay_probability * 100)}%`
                  : "n/a"}
              </p>
            </div>
            <div className="rounded bg-slate-900 px-2 py-1">
              <p className="text-xs text-slate-500">Expected delay</p>
              <p className="font-mono text-sm text-white">
                {typeof assessment.expected_delay_minutes === "number"
                  ? `${Math.round(assessment.expected_delay_minutes)} min`
                  : "n/a"}
              </p>
            </div>
          </div>

          {typeof assessment.error === "string" && assessment.error && (
            <p role="alert" className="mt-2 text-xs text-amber-300">
              Analysis warning: {assessment.error}
            </p>
          )}
          {(assessment.warnings?.length > 0 || assessment.top_factors?.length > 0) && (
            <details className="mt-2 rounded border border-slate-800 px-2 py-1">
              <summary className="cursor-pointer text-xs text-cyan-300">
                Model details and warnings
              </summary>
              {Array.isArray(assessment.warnings) && assessment.warnings.length > 0 && (
                <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-amber-300">
                  {assessment.warnings.map((warning, warningIndex) => <li key={warningIndex}>{warning}</li>)}
                </ul>
              )}
              {Array.isArray(assessment.top_factors) && assessment.top_factors.some(
                (factor) => factor !== null && typeof factor === "object" && !Array.isArray(factor),
              ) ? (
                <div className="mt-2">
                  <p className="text-xs font-semibold text-slate-200">
                    {getPredictionExplanationLabel(assessment.explanation_method)}
                  </p>
                  <p className="mt-1 text-[11px] text-slate-400">
                    {getPredictionExplanationCaption(assessment.explanation_method)}
                  </p>
                  <ul className="mt-2 space-y-2">
                    {assessment.top_factors.filter(
                      (factor) => factor !== null && typeof factor === "object" && !Array.isArray(factor),
                    ).map((factor, factorIndex) => (
                      <li key={`${factor.factor || "factor"}-${factorIndex}`} className="flex flex-wrap justify-between gap-x-4 text-xs">
                        <span className="text-slate-200">
                          {typeof factor.factor === "string" ? factor.factor : "Model factor"}
                          {typeof factor.effect === "string" ? ` — ${factor.effect}` : ""}
                        </span>
                        <span className="font-mono text-slate-400">
                          impact {typeof factor.impact === "number" ? factor.impact.toFixed(3) : "n/a"}
                        </span>
                        {factor.value !== undefined && factor.value !== null && (
                          <span className="w-full text-slate-500">Input: {String(factor.value)}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <p className="mt-2 text-xs text-slate-400">Model explanation is unavailable.</p>
              )}
            </details>
          )}
        </div>
      ))}

      <p className="text-xs leading-5 text-slate-500">
        {textOr(
          analysisResult.limitations,
          "ML delay estimates are advisory and do not authorize operational action.",
        )}
        {" "}
        {textOr(analysisResult.disclaimer, "")}
      </p>
    </div>
  );
}

function ResourceAgentResults({ resourceResult, selectedFlights = [] }) {
  if (!resourceResult || typeof resourceResult !== "object") {
    return <p className="text-sm text-slate-500">No Resource Agent result is available.</p>;
  }
  const coverage = resourceResult.flight_coverage || {};
  const freshness = resourceResult.data_freshness || {};
  const snapshotFingerprint = textOr(resourceResult.snapshot_fingerprint, "");
  const summary =
    resourceResult.resource_summary &&
    typeof resourceResult.resource_summary === "object"
      ? resourceResult.resource_summary
      : {};
  const affectedSummary =
    summary.affected_flights && typeof summary.affected_flights === "object"
      ? summary.affected_flights
      : {};
  const airportSummary =
    summary.airport_wide && typeof summary.airport_wide === "object"
      ? summary.airport_wide
      : {};
  const selectedKeys = new Set(selectedFlights.map(normalizeFlightReference));
  const affectedEntries = Object.entries(affectedSummary).filter(([flight]) =>
    selectedKeys.size === 0 || selectedKeys.has(normalizeFlightReference(flight)),
  );
  const renderStatusCounts = (counts) =>
    Object.entries(counts || {})
      .filter(([, count]) => typeof count === "number" && count > 0)
      .map(([status, count]) => `${status}: ${count}`)
      .join(" · ") || "No records returned";
  const groups = [
    ["Gate assessments", resourceResult.gate_assessments, (item) =>
      `${textOr(item.flight_number, "Flight unknown")} · gate ${textOr(item.assigned_gate, "not reported")} · ${textOr(item.status, "unknown")}`],
    ["Runway assessments", resourceResult.runway_assessments, (item) =>
      `${textOr(item.runway_code, "Runway unknown")} · ${textOr(item.status, "unknown")} · ${item.verified ? "verified" : "unverified"}`],
    ["Staff assessments", resourceResult.staff_assessments, (item) =>
      `${textOr(item.full_name || item.staff_id, "Staff record")} · ${textOr(item.role, "role unknown")} · ${textOr(item.status, "unknown")}`],
    ["Permission assessments", resourceResult.permission_assessments, (item) =>
      `${textOr(item.flight_number, "Flight unknown")} · ${textOr(item.resource_type, "Resource")} · ${textOr(item.status, "unknown")}`],
  ];

  return (
    <div className="space-y-3">
      <div className="grid gap-x-4 gap-y-1 rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-slate-300 sm:grid-cols-2 lg:grid-cols-4">
        <p>Assessment: {textOr(resourceResult.assessment_status, "unknown")}</p>
        <p>Airport: {textOr(resourceResult.airport_code, "unknown")}</p>
        <p>Flights normalized: {coverage.available ?? "n/a"} / {coverage.records_received ?? "n/a"}</p>
        <p
          title={snapshotFingerprint || undefined}
          className="truncate"
        >
          Snapshot: {snapshotFingerprint
            ? `${snapshotFingerprint.slice(0, 12)}${snapshotFingerprint.length > 12 ? "…" : ""}`
            : "unavailable"}
        </p>
        <p>Mode / sources: {textOr(resourceResult.data_mode, "unknown")} · {Array.isArray(resourceResult.data_sources) ? resourceResult.data_sources.join(", ") || "not reported" : "not reported"}</p>
        <p>Freshness: {textOr(freshness.snapshot_status, "unknown")} · {freshness.stale ? "stale" : "not marked stale"}</p>
        <p>Provider retrieved: {textOr(freshness.provider_retrieved_at, "not reported")}</p>
        <p>Assessment time: {textOr(resourceResult.assessment_timestamp, "unknown")}</p>
      </div>
      {affectedEntries.length > 0 ? (
        <div className="grid gap-2 sm:grid-cols-2">
          {affectedEntries.map(([flight, resources]) => (
            <article key={flight} className="rounded-lg border border-cyan-500/20 bg-slate-950 p-3">
              <div className="flex items-center justify-between gap-2">
                <h4 className="text-sm font-semibold text-cyan-200">{flight}</h4>
                <span className="text-[11px] text-slate-500">
                  Related conflicts: {typeof summary.related_conflicts === "number" ? summary.related_conflicts : "n/a"}
                </span>
              </div>
              <div className="mt-2 grid gap-x-3 gap-y-1 sm:grid-cols-2">
                {Object.entries(resources || {}).map(([type, counts]) => (
                  <p key={type} className="text-xs text-slate-300">
                    <span className="capitalize text-slate-500">{type}: </span>
                    {renderStatusCounts(counts)}
                  </p>
                ))}
              </div>
            </article>
          ))}
        </div>
      ) : (
        <p className="text-sm text-slate-500">No affected-flight resource summary was returned.</p>
      )}

      <details className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium text-slate-200">
          Airport-wide resource details
        </summary>
        <div className="mt-3 space-y-2">
          <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
            {Object.entries(airportSummary).map(([type, counts]) => (
              <p key={type} className="text-xs text-slate-300">
                <span className="capitalize text-slate-500">{type}: </span>{renderStatusCounts(counts)}
              </p>
            ))}
            <p className="text-xs text-slate-300">
              Airport-wide conflicts: {typeof summary.airport_wide_conflicts === "number" ? summary.airport_wide_conflicts : "n/a"}
            </p>
          </div>
          {groups.map(([title, items, describe]) => (
            <EvidenceSection
              key={title}
              title={`Detailed ${title.toLowerCase()}`}
              items={Array.isArray(items) ? items : []}
              renderItem={(item, index) => (
                <div key={`${title}-${item.staff_id || item.runway_code || item.flight_number || index}`}>
                  {describe(item)}
                  {Array.isArray(item.evidence) && item.evidence.length > 0 && (
                    <span className="mt-1 block text-xs text-cyan-300">
                      Evidence: {item.evidence.map((evidence) =>
                        `${evidence.source || "source unknown"} (${evidence.source_type || "type unknown"})${evidence.retrieved_at ? ` · ${evidence.retrieved_at}` : ""}`,
                      ).join("; ")}
                    </span>
                  )}
                  {Array.isArray(item.missing_information) && item.missing_information.length > 0 && (
                    <span className="mt-1 block text-xs text-amber-300">{item.missing_information.join(" ")}</span>
                  )}
                </div>
              )}
            />
          ))}
          <EvidenceSection
            title="Detailed recorded resource conflicts"
            items={resourceResult.conflicts}
            renderItem={(item) => (
              <>
                <span className="font-medium">{item.status || "UNKNOWN"} · {item.resource_type || "resource"}</span>
                <span className="block">{item.description || "Resource conflict record."}</span>
                {Array.isArray(item.affected_flights) && item.affected_flights.length > 0 && (
                  <span className="block text-xs text-slate-500">Flights: {item.affected_flights.join(", ")}</span>
                )}
              </>
            )}
          />
          <EvidenceSection
            title="Detailed resource advisory recommendations"
            items={resourceResult.advisory_recommendations}
            renderItem={(item) => (
              <>
                <span>{item.recommended_advisory_action || item.issue_description || "Review recorded resource evidence."}</span>
                {Array.isArray(item.affected_flights) && item.affected_flights.length > 0 && (
                  <span className="block text-xs text-slate-500">Flights: {item.affected_flights.join(", ")}</span>
                )}
              </>
            )}
          />
          <EvidenceSection
            title="Detailed missing or unverified resource evidence"
            items={resourceResult.missing_information}
            renderItem={(item) => item}
          />
        </div>
      </details>
      <p className="text-xs text-amber-300">
        Resource assessments are evidence-bounded and advisory; unknown or unverified conditions are not treated as available.
      </p>
    </div>
  );
}

function WorkflowSummary({ workflow }) {
  const input =
    workflow.input_data !== null &&
    typeof workflow.input_data === "object" &&
    !Array.isArray(workflow.input_data)
      ? workflow.input_data
      : {};
  const safeRuleResults = Array.isArray(workflow.rule_results)
    ? workflow.rule_results.filter(
        (result) =>
          result !== null && typeof result === "object" && !Array.isArray(result),
      )
    : [];
  const airport =
    textOr(workflow.planning_result?.airport, "") ||
    textOr(input.airport, "") ||
    textOr(workflow.airport, "");
  const flights = Array.isArray(input.affected_flights)
    ? input.affected_flights.filter((flight) => typeof flight === "string")
    : safeRuleResults
        .map((result) => result.flight_number)
        .filter((flight) => typeof flight === "string");

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="mb-4 flex items-center gap-2">
        <Plane size={20} className="text-sky-400" />
        <h3 className="font-semibold">Workflow Overview</h3>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <div className="rounded-lg bg-slate-950 p-4">
          <p className="text-xs text-slate-500">Airport</p>
          <p className="mt-1 text-lg font-semibold text-white">
            {textOr(airport, "N/A")}
          </p>
        </div>

        <div className="rounded-lg bg-slate-950 p-4">
          <p className="text-xs text-slate-500">Affected flights</p>
          <p className="mt-1 text-lg font-semibold text-white">
            {flights.length}
          </p>
          <p className="mt-1 break-words text-xs text-slate-400">
            {flights.join(", ") || "None listed"}
          </p>
        </div>

        <div className="rounded-lg bg-slate-950 p-4">
          <p className="text-xs text-slate-500">Workflow status</p>
          <p className="mt-1 break-words text-sm font-semibold text-sky-300">
            <span
              title={typeof workflow.status === "string" ? `API status: ${workflow.status}` : undefined}
            >
              {getWorkflowStatusLabel(workflow.status)}
            </span>
          </p>
        </div>
      </div>

      {typeof input.disruption === "string" && input.disruption && (
        <div className="mt-4">
          <p className="text-xs text-slate-500">Disruption details</p>
          <p className="mt-1 text-sm text-slate-300">
            {input.disruption}
          </p>
        </div>
      )}

      {typeof workflow.workflow_id === "string" && workflow.workflow_id && (
        <div className="mt-4">
          <p className="text-xs text-slate-500">Workflow ID</p>
          <p className="mt-1 break-all font-mono text-xs text-slate-300">
            {workflow.workflow_id}
          </p>
        </div>
      )}
    </section>
  );
}

export default function AIDecisions({ userRole }) {

  const navigate = useNavigate();
  const [sessionKey] = useState(getAIDecisionsSessionKey);
  const [savedView] = useState(() => getAIDecisionsView(sessionKey) || {});
  const [proposalSummary, setProposalSummary] = useState(null);
  const [proposalSummaryLoading, setProposalSummaryLoading] =
    useState(false);
  const [airport, setAirport] = useState(() => savedView.airport || "VGA");
  const [disruption, setDisruption] = useState(() => savedView.disruption || "");
  const [affectedFlights, setAffectedFlights] = useState(() => savedView.affectedFlights || "");
  const [operationalContext, setOperationalContext] = useState({
    gateFlight: "",
    gateId: "",
    gateStart: "",
    gateEnd: "",
    runwayCode: "",
    staffIds: [],
    staffDate: "",
    staffStart: "",
    staffEnd: "",
    permissionRequestId: "",
    ...savedView.operationalContext,
  });

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [workflow, setWorkflow] = useState(() => savedView.workflow || null);

  const [workflowIdToCheck, setWorkflowIdToCheck] = useState(() => savedView.workflowIdToCheck || "");
  const [retrievedWorkflow, setRetrievedWorkflow] = useState(() => savedView.retrievedWorkflow || null);
  const [fetchError, setFetchError] = useState(() => savedView.fetchError || "");
  const [isFetching, setIsFetching] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();

    setError("");
    setWorkflow(null);
    setRetrievedWorkflow(null);
    setFetchError("");

    const airportCode = airport.trim().toUpperCase();

    const flights = affectedFlights
      .split(",")
      .map((flight) => flight.trim())
      .filter(Boolean)
      .map((flight) => flight.toUpperCase());

    if (!/^[A-Z]{3,4}$/.test(airportCode)) {
      setError(
        "Enter a 3- or 4-letter airport code, such as VGA, HYD, DEL, or BLR."
      );
      return;
    }

    if (!disruption.trim() || flights.length === 0) {
      setError(
        "Enter the disruption details and at least one affected flight."
      );
      return;
    }

    let optionalInputs;
    try {
      optionalInputs = buildOperationalWorkflowInputs(
        operationalContext,
        airportCode,
      );
    } catch (validationError) {
      setError(validationError.message);
      return;
    }

    setLoading(true);

    try {
      const response = await api.post("/workflows/", {
        workflow_type: "airport_disruption",
        input_data: {
          airport: airportCode,
          disruption: disruption.trim(),
          affected_flights: flights,
          ...optionalInputs,
        },
      });

      const savedWorkflow = normalizeWorkflowResponse(response.data);
      setWorkflow(savedWorkflow);

      if (savedWorkflow.workflow_id) {
        setWorkflowIdToCheck(savedWorkflow.workflow_id);
      }
    } catch (err) {
      const detail = err.response?.data?.detail;

      console.error(
        "Workflow request failed:",
        err.response?.data || err.message
      );

      if (detail && typeof detail === "object") {
        if (detail.workflow_id) {
          setWorkflow({
            workflow_id: detail.workflow_id,
            status: detail.status || "failed",
            input_data: {
              airport: airportCode,
              disruption: disruption.trim(),
              affected_flights: flights,
            },
            planning_result: null,
            rule_results: [],
          });
        }

        setError(
          detail.message ||
            "The workflow failed. Check the backend terminal."
        );
      } else if (typeof detail === "string") {
        setError(detail);
      } else if (err.response?.status === 401) {
        setError("Your login session may have expired. Sign in again.");
      } else if (err.response?.status === 403) {
        setError("You are not authorized to start this workflow.");
      } else if (err.response?.status === 422) {
        setError("The backend rejected the request. Check the required fields.");
      } else {
        setError(
          err.message === "Network Error"
            ? "Cannot connect to the backend. Check that FastAPI is running."
            : "The workflow failed. Check the backend terminal."
        );
      }
    } finally {
      setLoading(false);
    }
  }

  async function fetchWorkflowById(event) {
    event.preventDefault();

    const id = workflowIdToCheck.trim();

    if (!id) {
      setFetchError("Please enter a workflow ID.");
      return;
    }

    setIsFetching(true);
    setFetchError("");
    setRetrievedWorkflow(null);

    try {
      const response = await api.get(
        `/workflows/${encodeURIComponent(id)}`
      );

      setRetrievedWorkflow(normalizeWorkflowResponse(response.data));
    } catch (err) {
      const statusCode = err.response?.status;
      const detail = err.response?.data?.detail;

      if (statusCode === 401) {
        setFetchError(
          "401 Unauthorized: The token is missing, expired, or invalid."
        );
      } else if (statusCode === 403) {
        setFetchError(
          "403 Forbidden: You may not have permission to access this workflow."
        );
      } else if (statusCode === 404) {
        setFetchError(
          "404 Not Found: Check the workflow ID and make sure it belongs to your account."
        );
      } else {
        setFetchError(
          typeof detail === "string"
            ? detail
            : detail?.message ||
                err.message ||
                "Failed to retrieve workflow."
        );
      }

      console.error(
        "Workflow retrieval failed:",
        err.response?.data || err.message
      );
    } finally {
      setIsFetching(false);
    }
  }

  const displayedWorkflow = retrievedWorkflow || workflow;

  const currentWorkflowId = displayedWorkflow?.workflow_id;

  useEffect(() => {
    saveAIDecisionsView(sessionKey, {
      airport,
      disruption,
      affectedFlights,
      operationalContext,
      workflow,
      workflowIdToCheck,
      retrievedWorkflow,
      fetchError,
    });
  }, [
    sessionKey,
    airport,
    disruption,
    affectedFlights,
    operationalContext,
    workflow,
    workflowIdToCheck,
    retrievedWorkflow,
    fetchError,
  ]);

  useEffect(() => {
    if (!currentWorkflowId) {
      setProposalSummary(null);
      return;
    }

    let cancelled = false;

    async function loadProposalSummary() {
      setProposalSummaryLoading(true);

      try {
        const data = await getActionProposals();

        const summary = summarizeWorkflowProposals(data, currentWorkflowId);

        if (!cancelled) {
          setProposalSummary(summary);
        }
      } catch (error) {
        console.error("Failed to load proposal summary:", error);

        if (!cancelled) {
          setProposalSummary(null);
        }
      } finally {
        if (!cancelled) {
          setProposalSummaryLoading(false);
        }
      }
    }

  loadProposalSummary();

    return () => {
      cancelled = true;
    };
  }, [currentWorkflowId]);

  const ruleResults = Array.isArray(displayedWorkflow?.rule_results)
    ? displayedWorkflow.rule_results
    : [];
  const selectedFlightNumbers = Array.isArray(displayedWorkflow?.input_data?.affected_flights)
    ? displayedWorkflow.input_data.affected_flights.filter(
        (flight) => typeof flight === "string",
      )
    : ruleResults
        .map((result) => result?.flight_number)
        .filter((flight) => typeof flight === "string");
  const selectedFlightKeys = new Set(
    selectedFlightNumbers.map(normalizeFlightReference),
  );
  const relevantRuleResults = ruleResults.filter(
    (result) =>
      result !== null &&
      typeof result === "object" &&
      !Array.isArray(result) &&
      (selectedFlightKeys.size === 0 ||
        selectedFlightKeys.has(normalizeFlightReference(result.flight_number)))
  );
  const formAirportCode = airport.trim().toUpperCase();
  const formAffectedFlights = affectedFlights
    .split(",")
    .map((flight) => flight.trim().toUpperCase())
    .filter(Boolean);
  const planningResult = displayedWorkflow?.planning_result;
  const analysisResult = displayedWorkflow?.analysis_result;

  const allRules = relevantRuleResults.flatMap((flightResult) =>
    Array.isArray(flightResult?.results)
      ? flightResult.results.filter(
          (rule) =>
            rule !== null && typeof rule === "object" && !Array.isArray(rule),
        )
      : [],
  );
  const ruleSummary = getRuleEvaluationSummary(allRules);

  return (
    <div className="space-y-6 p-6 text-white">
      <header className="flex items-center gap-3">
        <div className="rounded-xl bg-sky-400/10 p-3">
          <BrainCircuit size={28} className="text-sky-400" />
        </div>

        <div>
          <h2 className="text-2xl font-bold">AI Decisions</h2>
          <p className="mt-1 text-sm text-slate-400">
            Airport disruption planning and rule engine assessment.
          </p>
        </div>
      </header>

      <DecisionManagementQueue userRole={userRole} />

      <details className="rounded-xl border border-slate-800 bg-slate-900">
        <summary className="cursor-pointer list-none p-5 font-semibold text-slate-200 marker:hidden">
          Legacy planning workflow and retrieval tools
          <span className="mt-1 block text-xs font-normal text-slate-500">
            Existing workflow, rule-engine, and action-proposal functionality
          </span>
        </summary>
        <div className="space-y-6 border-t border-slate-800 p-5">
      <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
        <div className="mb-5 flex items-center gap-2">
          <Plane size={20} className="text-sky-400" />
          <h3 className="font-semibold">Start Airport Workflow</h3>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label
              htmlFor="airport"
              className="mb-2 block text-sm text-slate-300"
            >
              Airport Code
            </label>

            <input
              id="airport"
              value={airport}
              onChange={(event) =>
                setAirport(event.target.value.toUpperCase())
              }
              placeholder="VGA"
              maxLength={4}
              pattern="[A-Za-z]{3,4}"
              title="Enter a 3- or 4-letter airport code."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-3 text-sm outline-none focus:border-sky-400"
              required
            />
          </div>

          <div>
            <label
              htmlFor="disruption"
              className="mb-2 block text-sm text-slate-300"
            >
              Disruption Details
            </label>

            <textarea
              id="disruption"
              value={disruption}
              onChange={(event) => setDisruption(event.target.value)}
              placeholder="Example: Heavy rain causing flight delays"
              rows={3}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-3 text-sm outline-none focus:border-sky-400"
              required
            />
          </div>

          <div>
            <label
              htmlFor="flights"
              className="mb-2 block text-sm text-slate-300"
            >
              Affected Flight Numbers
            </label>

            <input
              id="flights"
              value={affectedFlights}
              onChange={(event) => setAffectedFlights(event.target.value)}
              placeholder="AI101, 6E202"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-3 text-sm outline-none focus:border-sky-400"
              required
            />

            <p className="mt-2 text-xs text-slate-500">
              Separate flight numbers with commas.
            </p>
          </div>

          <AdvancedOperationalContext
            airport={formAirportCode}
            affectedFlights={formAffectedFlights}
            userRole={userRole}
            value={operationalContext}
            onChange={setOperationalContext}
          />

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300"
            >
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-sky-400 px-4 py-3 font-semibold text-slate-950 hover:bg-sky-300 disabled:opacity-60"
          >
            {loading ? (
              <>
                <LoaderCircle size={18} className="animate-spin" />
                Running Workflow...
              </>
            ) : (
              <>
                <Play size={18} />
                Run Planning Workflow
              </>
            )}
          </button>
        </form>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
        <div className="mb-4 flex items-center gap-2">
          <Search size={20} className="text-sky-400" />
          <h3 className="font-semibold">Retrieve Existing Workflow</h3>
        </div>

        <form
          onSubmit={fetchWorkflowById}
          className="flex flex-col gap-3 sm:flex-row"
        >
          <input
            value={workflowIdToCheck}
            onChange={(event) =>
              setWorkflowIdToCheck(event.target.value)
            }
            placeholder="Enter workflow ID"
            className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-3 text-sm outline-none focus:border-sky-400"
            required
          />

          <button
            type="submit"
            disabled={isFetching}
            className="flex items-center justify-center gap-2 rounded-lg bg-sky-400 px-5 py-3 font-semibold text-slate-950 hover:bg-sky-300 disabled:opacity-60"
          >
            {isFetching ? (
              <>
                <LoaderCircle size={18} className="animate-spin" />
                Fetching...
              </>
            ) : (
              <>
                <Search size={18} />
                Fetch Workflow
              </>
            )}
          </button>
        </form>

        {fetchError && (
          <p
            role="alert"
            className="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300"
          >
            {fetchError}
          </p>
        )}

        {retrievedWorkflow && (
          <p className="mt-3 text-sm text-emerald-300">
            Saved workflow retrieved successfully.
          </p>
        )}
      </section>

      {displayedWorkflow && (
        <>
          <WorkflowSummary workflow={displayedWorkflow} />

          <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <BrainCircuit size={22} className="text-sky-400" />
              <p className="mt-3 text-sm text-slate-400">
                Research
              </p>
              <p className="mt-1 text-sm font-semibold text-white">
                {textOr(displayedWorkflow.research_result?.status, "Not available")}
              </p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <BrainCircuit size={22} className="text-cyan-400" />
              <p className="mt-3 text-sm text-slate-400">
                Analysis Agent
              </p>
              <p className="mt-1 text-sm font-semibold text-white">
                {textOr(analysisResult?.status, "Not available")}
              </p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <ShieldCheck size={22} className="text-emerald-400" />
              <p className="mt-3 text-sm text-slate-400">
                Resource normalization
              </p>
              <p className="mt-1 text-sm font-semibold text-white">
                {displayedWorkflow.resource_result?.flight_coverage?.available ?? "n/a"} / {displayedWorkflow.resource_result?.flight_coverage?.records_received ?? "n/a"}
              </p>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900 p-4">
              <CloudRain size={22} className="text-amber-400" />
              <p className="mt-3 text-sm text-slate-400">
                Triggered rules
              </p>
              <p className="mt-1 text-sm font-semibold text-white">
                {ruleSummary.triggered} triggered · {ruleResults.length} flights
              </p>
              <p className="mt-1 text-xs text-slate-500">
                {ruleSummary.evaluatedNotTriggered} evaluated, not triggered · {ruleSummary.notEvaluated} not evaluated · {ruleSummary.unknownEvaluation} unknown evaluation status
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Unknown severity: {ruleSummary.unknownSeverity}
              </p>
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <ShieldCheck size={20} className="text-emerald-400" />
              <h3 className="text-lg font-semibold">Operational Resource Results</h3>
            </div>

            <OperationalResourceResults
              workflow={displayedWorkflow}
              ruleResults={relevantRuleResults}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <BrainCircuit size={20} className="text-cyan-400" />
              <h3 className="text-lg font-semibold">Analysis Agent Results</h3>
            </div>

            <AnalysisResults
              analysisResult={analysisResult}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <ShieldCheck size={20} className="text-cyan-400" />
              <h3 className="text-lg font-semibold">Resource Agent Results</h3>
            </div>
            <ResourceAgentResults
              key={displayedWorkflow.workflow_id}
              resourceResult={displayedWorkflow.resource_result}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <FileText size={20} className="text-sky-400" />
              <h3 className="text-lg font-semibold">Planning Agent Results</h3>
            </div>

            <PlanningResults
              planningResult={planningResult}
              workflowOutcomeType={displayedWorkflow.decision_context?.workflow_outcome_type}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <BrainCircuit size={20} className="text-cyan-400" />
              <h3 className="text-lg font-semibold">Decision Agent Context</h3>
            </div>
            <DecisionAgentContext
              context={displayedWorkflow.decision_context}
              recommendations={displayedWorkflow.decision_recommendations}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-5 flex items-center gap-2">
              <ShieldCheck size={20} className="text-emerald-400" />
              <h3 className="text-lg font-semibold">
                Rule Engine Results
              </h3>
            </div>

            <RuleEngineResults
              ruleResults={relevantRuleResults}
              selectedFlights={selectedFlightNumbers}
            />
          </section>

          {/* FINAL AI DECISION */}
          <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
            <div className="mb-4 flex items-center gap-2">
              <ShieldCheck size={22} className="text-sky-400" />
              <h3 className="text-lg font-semibold">Final AI Decision</h3>
            </div>

            {["GRANT", "HOLD", "DELAY"].includes(
              String(displayedWorkflow.decision || "").toUpperCase()
            ) ? (
              <div className="rounded-lg border border-sky-500/30 bg-slate-950 p-5">
                <p className="text-sm text-slate-400">
                  Decision generated by RULE-009
                </p>
                <p className="mt-2 text-3xl font-bold text-sky-300">
                  {String(displayedWorkflow.decision).toUpperCase()}
                </p>
                <p className="mt-3 text-sm text-slate-400">
                  {String(displayedWorkflow.decision).toUpperCase() === "GRANT"
                    ? "All required rule checks passed."
                    : String(displayedWorkflow.decision).toUpperCase() === "HOLD"
                      ? "Advisory review state only; it is not an instruction to physically hold an aircraft."
                    : "Delay-related risks require operational review."}
                </p>
              </div>
            ) : (
              <p className="text-sm text-amber-300">
                Final decision is not available for this workflow.
              </p>
            )}

            <p className="mt-4 text-xs text-amber-300">
              Advisory only. This decision does not authorize automatic
              operational actions or replace official airport and ATC approval.
            </p>
          </section>

          {/* ACTION PROPOSAL SUMMARY */}

          {currentWorkflowId && (
  <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">

    <div className="flex flex-wrap items-center justify-between gap-4">

      <div>
        <h3 className="text-lg font-semibold text-white">
          Action Proposal Summary
        </h3>

        <p className="mt-1 text-sm text-slate-400">
          Action proposals currently associated with this workflow; no action is executed automatically.
        </p>
      </div>

      <button
        type="button"
        onClick={() =>
          navigate(
            `/action-proposals?workflow_id=${encodeURIComponent(
              currentWorkflowId
            )}`
          )
        }
        className="flex items-center gap-2 rounded-lg bg-sky-400 px-4 py-3 text-sm font-semibold text-slate-950 hover:bg-sky-300"
      >
        <ClipboardCheck size={18} />

        View Action Proposals

        <ArrowRight size={16} />
      </button>

    </div>

    {proposalSummaryLoading ? (

      <p className="mt-5 text-sm text-slate-400">
        Loading proposal summary...
      </p>

    ) : proposalSummary ? (

      <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">

        {[
          ["Generated", proposalSummary.total],
          ["Validated", proposalSummary.validated],
          ["Pending", proposalSummary.pending],
          ["Approved", proposalSummary.approved],
          ["Rejected", proposalSummary.rejected],
          ["Not Started", proposalSummary.notStarted],
        ].map(([label, value]) => (

          <div
            key={label}
            className="rounded-lg bg-slate-950 p-4"
          >
            <p className="text-xs text-slate-400">
              {label}
            </p>

            <p className="mt-2 text-2xl font-bold text-white">
              {value}
            </p>
          </div>

        ))}

      </div>

    ) : (

      <p className="mt-5 text-sm text-slate-400">
        Proposal summary is currently unavailable.
      </p>

    )}

  </section>
)}

          <p className="text-xs leading-5 text-slate-500">
            Operational note: Planning and rule engine outputs are
            advisory information. Verify live weather, flight status,
            runway conditions, and authorized operational procedures
            before making real-world decisions.
          </p>
        </>
      )}

      {!displayedWorkflow && !loading && (
        <div className="rounded-xl border border-slate-800 bg-slate-900 p-8 text-center">
          <ClipboardList
            size={36}
            className="mx-auto mb-3 text-slate-600"
          />
          <p className="font-medium text-slate-300">
            No workflow selected
          </p>
          <p className="mt-2 text-sm text-slate-500">
            Run a new workflow or retrieve an existing workflow ID
            to display its results here.
          </p>
        </div>
      )}
        </div>
      </details>
    </div>
  );
}
