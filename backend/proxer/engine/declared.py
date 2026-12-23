"""Steps of job definitions whose options are the desired state itself (models.DECLARING): a folder on the NAS, a DNS
record, a proxy host. They are read without a run, so a check knows about them before the job ran for the first time.

Here is what those kinds share: finding the steps about one connection, and adding a step to the job that the pages
write into.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from ..models import Integration, JobDef, PipelineStep, Stage

log = logging.getLogger(__name__)
Found = tuple[str, PipelineStep]  # the id of the job and its step


def steps_of(jd: JobDef, action: str, connection: str) -> list[Found]:
    return [(jd.id, st) for stage in jd.stages for st in stage.steps
            if st.action == action and st.target == connection]


def job_steps(store: Any, action: str, connection: str) -> list[Found]:
    """The steps of every job with this action on this connection, by the id of the job."""
    return [f for jd in sorted(store.list_jobdefs(), key=lambda j: j.id) for f in steps_of(jd, action, connection)]


def targets(jd: JobDef, *actions: str) -> list[str]:
    """The connections the steps with these actions are about."""
    return sorted({st.target for stage in jd.stages for st in stage.steps if st.action in actions and st.target})


def is_there(store: Any, step: PipelineStep) -> bool:
    """Whether a saved job still has this step: a job can be changed while it runs."""
    def said(st: PipelineStep) -> tuple[dict[str, Any], Any]:
        return {k: v for k, v in st.options.items() if v is not None}, st.hosts

    return any(said(st) == said(step) for _, st in job_steps(store, step.action, str(step.target)))


@dataclass(frozen=True)
class Home:
    """The job a page writes its steps into. Made with the first one."""
    id: str
    name: str
    description: str
    stage: str
    actions: tuple[str, ...]  # what belongs together in one stage

    def add(self, jd: JobDef | None, step: PipelineStep) -> JobDef:
        """``jd`` (the saved job, None when there is none) with one more step, at the end of its last stage that holds
        only steps of this kind."""
        if jd is None:
            return JobDef(id=self.id, name=self.name, description=self.description,
                          stages=[Stage(name=self.stage, steps=[step])])
        jd = jd.model_copy(deep=True)
        if (stage := next((s for s in reversed(jd.stages) if all(x.action in self.actions for x in s.steps)), None)):
            stage.steps.append(step)
        else:
            jd.stages.append(Stage(name=self.stage, steps=[step]))
        return jd


def replace_options(jd: JobDef, step: PipelineStep, options: dict[str, Any]) -> JobDef:
    """The job with other options in this step."""
    jd = jd.model_copy(deep=True)
    for stage in jd.stages:
        stage.steps = [st.model_copy(update={"options": options}) if st == step else st for st in stage.steps]
    return jd


def change_step(jd: JobDef, step: PipelineStep, options: dict[str, Any] | None) -> JobDef | None:
    """The job with other options in this step, or without it (None). A stage without steps goes; None: so does the
    job, it has nothing left to do. KeyError when the job does not have the step."""
    if not any(st == step for stage in jd.stages for st in stage.steps):
        raise KeyError(step.name)
    if options is not None:
        return replace_options(jd, step, options)
    jd = jd.model_copy(deep=True)
    for stage in jd.stages:
        stage.steps = [st for st in stage.steps if st != step]
    jd.stages = [s for s in jd.stages if s.steps]
    return jd if jd.stages else None


def home_job(store: Any, home: Home) -> JobDef | None:
    """The saved job a page writes into, None when there is none yet. HTTPException 409 for one that does not load:
    it must not be written over."""
    try:
        return store.get_jobdef(home.id)
    except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError):
        raise HTTPException(409, f"jobs/{home.id}.yaml does not load: repair it first") from None


def save_all(store: Any, jobs: list[JobDef], integ: Integration | None, actor: str) -> None:
    """Save jobs and the connection their steps came from. The jobs come first: when a write fails, the entries are
    still in the connection, and the jobs get back what they were."""
    done: list[tuple[str, JobDef | None]] = []
    try:
        for jd in jobs:
            done.append((jd.id, store.get_jobdef(jd.id)))
            store.save_jobdef(jd, actor=actor)
        if integ is not None:
            store.save_integration(integ)
    except OSError:
        for job_id, was in reversed(done):
            try:  # each on its own: a full disk still lets a new file go
                if was is not None:
                    store.save_jobdef(was, actor=actor)
                else:
                    store.delete_jobdef(job_id, actor=actor)
            except OSError as e:
                log.error("jobs/%s.yaml could not be put back after a failed write: %s", job_id, type(e).__name__)
        raise
