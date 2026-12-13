# 1. Introduction and Background

## 1.1 Context
Modern applications are commonly built as **microservices** — many small, independent services that each handle one part of a larger job. Each service runs on shared computing hardware, and its most contended resource is usually the **Central Processing Unit (CPU)**. The CPU percentage describes how busy the processor is at a given moment. When a service receives work faster than it can process it, requests begin to wait in a **queue**; the queue grows, response times rise, and if the pressure continues the service can degrade or fail.

Site Reliability Engineering (SRE) teams monitor these systems using tools that collect **telemetry** — measurements such as CPU utilisation, queue length, request arrival rate and processing rate. In most deployments the monitoring is *reactive*: an alarm fires once a threshold has already been crossed, by which point users are already affected.

## 1.2 Motivation
If the warning could arrive **earlier** — before the CPU actually saturates — operators would have time to act (for example, to shed load or add capacity). This project explores that idea: can ordinary CPU and queue telemetry be used to *anticipate* an imminent CPU-related failure, and to present that warning in a form that helps a human decide what to do?

The motivation is practical rather than theoretical. Over-provisioning hardware to absorb every possible spike is expensive; under-provisioning risks outages. A lightweight predictor that gives a usable early warning, without heavyweight enterprise tooling, would be valuable to small teams and self-managed infrastructure.

## 1.3 What this project is
**CPU Spike Predictor** is a machine-learning decision-support **research prototype**. Despite the title, the system does not forecast a future CPU *value*; it **classifies whether a CPU-related failure is imminent** within a short forward window, using ten CPU/queue measurements. A separate **Decision Advisor** layer adds:
- an estimated **time-to-failure** (TTF) with low/median/high bands,
- **cost-aware ranking** of possible operator actions,
- **explanations** of which inputs drove the score,
- **alert grouping** and **drift advisories**.

Predictions are served through a **FastAPI** web service and a **live CSV reader** that watches upstream telemetry files. Importantly, the prototype **recommends** actions but does **not execute** them — high-impact operations remain under human control.

## 1.4 Relationship to other components
The predictor consumes data produced elsewhere:
- **Component 2 — Queue-Aware CPU Spike Analyzer:** the source of CPU, queue and incident telemetry and the historical failure ground truth.
- **Component 3 — MUP (Memory Usage Predictor):** a separate memory-risk signal, used only in downstream decision rules, never as a classifier input.

These are treated as **external data sources** and are described only where they affect the graded system's design.

## 1.5 Report structure
The remainder of the report defines the problem, aim and scope (Chapter 2); reviews relevant literature (Chapter 3); specifies functional and non-functional requirements (Chapter 4); describes the architecture (Chapter 5) and justifies technology choices (Chapter 6); documents the implementation and the specialist knowledge behind it (Chapter 7); reports testing and evaluation (Chapter 8); discusses security, ethics and limitations (Chapter 9); assesses commercialisation (Chapter 10); and closes with discussion, conclusions and future work (Chapter 11). A running theme is a clear separation between what is **implemented and verified** and what is **proposed or currently unsupported** by the data.
