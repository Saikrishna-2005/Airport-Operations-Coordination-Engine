import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status

from app.agents.decision_agent import (
    DecisionRuleConfig,
    evidence_is_stale,
)
from app.core.permissions import require_roles
from app.database.connection import get_db_connection
from app.database.audit import log_audit_event

from app.agents.action_schemas import (
    ActionProposalCreate,
    ActionProposalResponse,
    ActionReviewRequest,
)

from app.agents.safety_validator import validate_action
from app.agents.action_generator import generate_action_proposals


router = APIRouter(
    prefix="/actions",
    tags=["AI Action Approval"],
)


def _stored_json(value):
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _contains_stale_source(value, now, config) -> bool:
    if isinstance(value, list):
        return any(_contains_stale_source(item, now, config) for item in value)
    if not isinstance(value, dict):
        return False
    if (
        str(value.get("snapshot_status") or "").upper() == "STALE_CACHED"
        or str(value.get("data_mode") or "").lower() == "stale_cached"
        or value.get("stale") is True
    ):
        return True
    if value.get("provider") and (
        "retrieved_at" in value or "fresh" in value
    ):
        if evidence_is_stale(value, now, config):
            return True
    return any(_contains_stale_source(item, now, config) for item in value.values())


def _proposal_has_stale_evidence(row, action_id: str) -> bool:
    now = datetime.now(timezone.utc)
    config = DecisionRuleConfig.from_environment()
    planning = _stored_json(row["planning_result"])
    research = _stored_json(row["research_result"])

    if row["workflow_type"] == "operational_decision_analysis":
        if not isinstance(planning, dict):
            return True
        if planning.get("analysis_mode") == "retrospective":
            return True
        recommendation = next(
            (
                item for item in planning.get("recommendations", [])
                if isinstance(item, dict)
                and item.get("decision_id") == action_id
            ),
            None,
        )
        if recommendation is None:
            return True
        finding = next(
            (
                item for item in planning.get("findings", [])
                if isinstance(item, dict)
                and item.get("finding_id") == recommendation.get("finding_id")
            ),
            None,
        )
        evidence = finding.get("evidence") if isinstance(finding, dict) else None
        if not isinstance(evidence, list) or not evidence:
            return True
        return any(
            not isinstance(item, dict) or evidence_is_stale(item, now, config)
            for item in evidence
        )

    return _contains_stale_source(research, now, config) or _contains_stale_source(
        planning, now, config
    )


def _save_action_memory(action: dict, created_by: str) -> None:
    try:
        from app.services.memory_service import save_automatic_memory

        save_automatic_memory(
            workflow_id=action["workflow_id"],
            airport=action["airport"],
            memory_type="action",
            summary=(
                f"Action proposed: {action['description']} "
                f"(target: {action.get('target_flight') or 'unspecified flight'}). "
                f"Approval status: {action['approval_status']}; "
                f"execution status: {action['execution_status']}."
            ),
            created_by=created_by,
            deduplication_key=f"action:{action['action_id']}",
            evidence={
                "source": "action_proposal_creation",
                "action_id": action["action_id"],
                "action_type": action["action_type"],
                "approval_status": action["approval_status"],
                "execution_status": action["execution_status"],
                "validation_status": action["validation_status"],
            },
            action_id=action["action_id"],
            proposal_id=action["action_id"],
            flight_instance_identity=action.get("target_flight"),
            source_freshness="application_generated",
        )
    except Exception:
        from app.logger import logger
        logger.exception("Failed to create Action Memory for proposal %s", action.get("action_id"))

@router.post("/proposals/generate/{workflow_id}")
def generate_workflow_action_proposals(
    workflow_id: str,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    # Step 1: Retrieve the workflow
    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT
                workflow_id,
                requested_by,
                input_data,
                planning_result,
                research_result,
                rule_results,
                gate_result
            FROM workflows
            WHERE workflow_id = ?
              AND (requested_by = ? OR ? = 'admin')
            """,
            (
                workflow_id,
                current_user["user_id"],
                current_user["role"],
            ),
        ).fetchone()

    finally:
        connection.close()

    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Workflow not found or access denied.",
        )

    # Step 2: Retrieve stored workflow information
    input_data = json.loads(row["input_data"])

    planning_result = (
        json.loads(row["planning_result"])
        if row["planning_result"]
        else None
    )

    research_result = (
        json.loads(row["research_result"])
        if row["research_result"]
        else None
    )

    rule_results = (
        json.loads(row["rule_results"])
        if row["rule_results"]
        else []
    )
    gate_result = (
        json.loads(row["gate_result"])
        if row["gate_result"]
        else None
    )

    if not planning_result:
        raise HTTPException(
            status_code=409,
            detail="Workflow does not contain a valid planning result.",
        )

    airport = input_data["airport"].strip().upper()

    affected_flights = {
        flight.strip().upper()
        for flight in input_data.get("affected_flights", [])
    }

    # Step 3: Generate action proposals
    try:
        generated_result = generate_action_proposals(
            workflow_id=workflow_id,
            airport=airport,
            planning_result=planning_result,
            research_result=research_result,
            rule_results=rule_results,
            gate_information=gate_result or {},
        )

    except Exception as exc:
        from app.logger import logger

        logger.exception(
            "Action proposal generation failed: %s",
            workflow_id,
        )

        raise HTTPException(
            status_code=502,
            detail="Action proposal generation failed.",
        ) from exc

    created_actions = []

    # Step 4: Validate and save generated proposals
    connection = get_db_connection()

    try:
        for action in generated_result.actions:

            validation = validate_action(action)

            errors = list(validation.errors)

            # Verify target flight against workflow inputs
            if (
                action.target_flight
                and action.target_flight.strip().upper()
                not in affected_flights
            ):
                errors.append(
                    "Target flight does not belong to this workflow."
                )

            validation_status = (
                "validated" if not errors else "failed"
            )

            action_id = str(uuid.uuid4())

            connection.execute(
                """
                INSERT INTO action_proposals (
                    action_id,
                    workflow_id,
                    airport,
                    action_type,
                    description,
                    target_flight,
                    payload,
                    validation_status,
                    approval_status,
                    execution_status,
                    proposed_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    workflow_id,
                    airport,
                    action.action_type,
                    action.description,
                    action.target_flight,
                    json.dumps(action.payload),
                    validation_status,
                    "pending",
                    "not_started",
                    current_user["user_id"],
                ),
            )

            created_actions.append({
                "action_id": action_id,
                "workflow_id": workflow_id,
                "airport": airport,
                "action_type": action.action_type,
                "description": action.description,
                "target_flight": action.target_flight,
                "validation_status": validation_status,
                "validation_errors": errors,
                "approval_status": "pending",
                "execution_status": "not_started",
            })

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    for action in created_actions:
        _save_action_memory(action, current_user["user_id"])

    # Step 5: Record audit events
    for action in created_actions:

        log_audit_event(
            user_id=current_user["user_id"],
            action="AI_ACTION_PROPOSED",
            resource_type="action_proposal",
            resource_id=action["action_id"],
            details={
                "workflow_id": workflow_id,
                "action_type": action["action_type"],
                "validation_status": action["validation_status"],
                "validation_errors": action["validation_errors"],
                "approval_status": "pending",
            },
        )

    return {
        "workflow_id": workflow_id,
        "airport": airport,
        "generated_count": len(created_actions),
        "actions": created_actions,
    }

@router.post(
    "/proposals",
    response_model=list[ActionProposalResponse],
    status_code=status.HTTP_201_CREATED,
)
def create_action_proposals(
    request: ActionProposalCreate,
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    connection = get_db_connection()
    created_actions = []

    try:
        workflow = connection.execute(
            """
            SELECT workflow_id, input_data
            FROM workflows
            WHERE workflow_id = ?
              AND (requested_by = ? OR ? = 'admin')
            """,
            (request.workflow_id, current_user["user_id"], current_user["role"]),
        ).fetchone()

        if workflow is None:
            raise HTTPException(
                status_code=404,
                detail="Workflow not found.",
            )

        input_data = json.loads(workflow["input_data"])
        if request.airport.strip().upper() != input_data["airport"].strip().upper():
            raise HTTPException(status_code=422, detail="Airport must match workflow airport.")
        affected = {f.strip().upper() for f in input_data.get("affected_flights", [])}
        for action in request.actions:
            if action.target_flight and action.target_flight.strip().upper() not in affected:
                raise HTTPException(status_code=422, detail="Target flight does not belong to this workflow.")
        for action in request.actions:

            validation = validate_action(action)

            action_id = str(uuid.uuid4())

            approval_status = (
                "pending"
                if validation.is_valid
                else "rejected"
            )

            connection.execute(
                """
                INSERT INTO action_proposals (
                    action_id,
                    workflow_id,
                    airport,
                    action_type,
                    description,
                    target_flight,
                    payload,
                    validation_status,
                    approval_status,
                    execution_status,
                    proposed_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    request.workflow_id,
                    request.airport.upper(),
                    action.action_type,
                    action.description,
                    action.target_flight,
                    json.dumps(action.payload),
                    validation.status,
                    approval_status,
                    "not_started",
                    current_user["user_id"],
                ),
            )

            created_actions.append(
                ActionProposalResponse(
                    action_id=action_id,
                    workflow_id=request.workflow_id,
                    airport=request.airport.upper(),
                    action_type=action.action_type,
                    description=action.description,
                    target_flight=action.target_flight,
                    validation_status=validation.status,
                    approval_status=approval_status,
                    execution_status="not_started",
                )
            )

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    for action in created_actions:
        _save_action_memory(
            {
                "workflow_id": action.workflow_id,
                "airport": action.airport,
                "description": action.description,
                "target_flight": action.target_flight,
                "approval_status": action.approval_status,
                "execution_status": action.execution_status,
                "validation_status": action.validation_status,
                "action_id": action.action_id,
                "action_type": action.action_type,
            },
            current_user["user_id"],
        )

    for action in created_actions:
        log_audit_event(
            user_id=current_user["user_id"],
            action="AI_ACTION_PROPOSED",
            resource_type="action_proposal",
            resource_id=action.action_id,
            details={
                "workflow_id": action.workflow_id,
                "action_type": action.action_type,
                "validation_status": action.validation_status,
                "approval_status": action.approval_status,
            },
        )

    return created_actions


@router.get("/proposals")
def get_action_proposals(
    current_user: dict = Depends(require_roles("admin", "operator")),
):
    connection = get_db_connection()

    try:
        rows = connection.execute(
            """
            SELECT a.*, w.workflow_type
            FROM action_proposals AS a
            JOIN workflows AS w ON w.workflow_id = a.workflow_id
            WHERE w.requested_by = ? OR ? = 'admin'
            ORDER BY a.created_at DESC
            """,
            (current_user["user_id"], current_user["role"]),
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


@router.patch("/proposals/{action_id}/review")
def review_action_proposal(
    action_id: str,
    review: ActionReviewRequest,
    current_user: dict = Depends(require_roles("admin")),
):
    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT a.action_id, a.workflow_id, a.airport, a.action_type, a.description,
                   a.target_flight, a.validation_status, a.approval_status, a.version,
                   a.execution_status, w.workflow_type, w.planning_result, w.research_result
            FROM action_proposals AS a
            JOIN workflows AS w ON w.workflow_id = a.workflow_id
            WHERE action_id = ?
            """,
            (action_id,),
        ).fetchone()

        if row is None:
            raise HTTPException(
                status_code=404,
                detail="Action proposal not found.",
            )

        if row["validation_status"] != "validated":
            raise HTTPException(
                status_code=400,
                detail="Only validated actions can be reviewed.",
            )

        if row["approval_status"] != "pending":
            raise HTTPException(
                status_code=409,
                detail="Action has already been reviewed.",
            )

        if (
            review.expected_version is not None
            and review.expected_version != row["version"]
        ):
            raise HTTPException(
                status_code=409,
                detail="Action review version is stale. Refresh before reviewing.",
            )

        if review.decision == "approved" and _proposal_has_stale_evidence(
            row, action_id
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Stale or unverifiable evidence cannot authorize this action. "
                    "Revalidate the evidence before approval."
                ),
            )

        expected_version = row["version"]
        cursor = connection.execute(
            """
            UPDATE action_proposals
            SET approval_status = ?,
                reviewed_by = ?,
                review_comment = ?,
                version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE action_id = ?
              AND approval_status = 'pending'
              AND version = ?
            """,
            (
                review.decision,
                current_user["user_id"],
                review.review_comment,
                action_id,
                expected_version,
            ),
        )

        if cursor.rowcount != 1:
            raise HTTPException(
                status_code=409,
                detail="Action review conflict. Please retry.",
            )

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    try:
        from app.services.memory_service import (
            capture_human_decision,
            update_action_memory_review,
        )

        update_action_memory_review(action_id, review.decision)
        capture_human_decision(
            workflow_id=row["workflow_id"],
            airport=row["airport"],
            action_id=action_id,
            decision=review.decision,
            reviewer_id=current_user["user_id"],
            review_comment=review.review_comment,
            target_flight=row["target_flight"],
        )
    except Exception:
        from app.logger import logger
        logger.exception("Failed to capture action decision memory for %s", action_id)

    log_audit_event(
        user_id=current_user["user_id"],
        action=(
            "AI_ACTION_APPROVED"
            if review.decision == "approved"
            else "AI_ACTION_REJECTED"
        ),
        resource_type="action_proposal",
        resource_id=action_id,
        details={
            "decision": review.decision,
            "review_comment": review.review_comment,
            "reviewed_version": expected_version,
        },
    )

    return {
        "action_id": action_id,
        "approval_status": review.decision,
        "reviewed_by": current_user["user_id"],
        "review_comment": review.review_comment,
        "version": expected_version + 1,
    }
