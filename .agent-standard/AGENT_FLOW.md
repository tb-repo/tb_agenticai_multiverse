# How the Agent Setup Works in Practice

This graph separates the **portable runtime behavior** from **host/caller behavior**. The runtime does not autonomously decide which mythological roles to dispatch: a caller supplies the bounded task and explicit workflow steps. Role labels may map to separate agents, constrained prompts, or human-reviewed steps, depending on the host.

```mermaid
flowchart TD
    U[User request] --> H[Host loads workspace instructions]
    H --> BR[Brahma role frames scope, risk, data,<br/>criteria, and whether roles are needed]
    BR --> P[Runtime validates project profile]
    P -->|Invalid| STOP[Stop or request correction]
    P -->|Valid| T[Caller provides bounded task capsule<br/>and explicit role-step plan]
    T --> V[Runtime validates task against profile<br/>and applies risk/data/limit baselines]
    V -->|Invalid| STOP
    V -->|Valid| VP[Runtime validates the plan and required role coverage<br/>before any child step executes]
    VP -->|Invalid plan| STOP
    VP -->|Valid plan| ROUTE[Runtime resolves profile-to-backend mapping<br/>and checks critical Shiva/Vishnu identity separation]
    ROUTE --> DC{Upfront 2-round Design Council<br/>for elevated/critical/tradeoffs?}
    DC -->|Yes| DC1[Council Round 1: independent read-only<br/>role POVs without peer drafts]
    DC1 --> DC2[Council Round 2: peer critique &<br/>agree/disagree check]
    DC2 -->|Disagreement or approval required| H5W[Brahma 5W2H Decision Brief<br/>Who/What/When/Where/Why/How/How much]
    H5W -->|Denied / unresolved| STOP
    H5W -->|Human approved| PLAN[WorkflowOrchestrator runs the supplied ordered plan serially<br/>No autonomous planner or DAG scheduler is present]
    DC2 -->|Unanimous & no gate needed| PLAN
    DC -->|No / routine| PLAN
    PLAN --> ROLE{Role assigned to this step?}
    ROLE -. if clarification is needed .-> S[Saraswati<br/>requirements clarification]
    ROLE -. if design is material .-> A[Vishvakarma<br/>architecture/design]
    ROLE -. for elevated/critical review .-> PV[Parvati<br/>security/governance]
    ROLE -. for implementation work .-> VN[Vishnu<br/>build]
    ROLE -. for independent checks .-> SH[Shiva<br/>verification]
    ROLE -. for coordination/reconciliation .-> BR
    S --> STEP
    A --> STEP
    PV --> STEP
    VN --> STEP
    SH --> STEP
    BR --> STEP

    STEP[Runtime starts one bounded role step<br/>and selects backend by model_profile] --> M[Backend prepares canonical model request]
    M --> DISC{External disclosure approval<br/>configured in profile?}
    DISC -->|Yes| DA[Host approval service reviews<br/>exact request and digest]
    DA -->|Denied / unavailable| STOP
    DA -->|Approved| MB[Host provider adapter sends<br/>the same prepared request]
    DISC -->|No| MB
    MB -->|Provider response| MR[Runtime checks response identity,<br/>usage, limits, and output size]
    MR -->|Invalid, over limit, or required usage missing| STOP
    MR -->|Tool request| TB[ToolBroker checks active run/task/role,<br/>operation, path, and approval requirement]
    TB -->|Denied| STOP
    TB -->|Approval required| TA[Trusted host tool-action approval service]
    TA -->|Denied / unavailable| STOP
    TA -->|Approved| TH[Registered trusted host tool handler]
    TB -->|No approval required| TH
    TH -->|Tool result added to this step's history| M
    MR -->|Final result| RES[Runtime validates result contract rules,<br/>evidence links, and acceptance criteria]
    RES -->|Invalid / incomplete| STOP
    RES -->|Step complete| NEXT{More planned steps?}
    NEXT -->|Yes| PLAN
    NEXT -->|No| INT[Brahma/caller integrates and reconciles outcomes]
    INT --> F[Final response to user]

    MB -. exposed activity only .-> UM[Adapter writes usage metadata event]
    TH -. exposed activity only .-> UM
    UM --> DB[(Local SQLite usage ledger)]
    STEP -. run/action metadata .-> J[(Runtime metadata journal)]
    DB -. user-requested analysis only .-> SR[spend_report.py or budget_check.py<br/>Deterministic; never gates routine runs]

    HOST[Host/project integration still required:<br/>provider and tool adapters, sandbox, native permissions,<br/>safe handlers, secrets, monitoring, recovery] -. implement and verify .-> H
    HOST -. approval UI/channel .-> DA
    HOST -. tool-action approval UI/channel .-> TA
    HOST -. real provider adapter .-> MB
    HOST -. real tool handlers .-> TH

    classDef implemented fill:#e8f5e9,stroke:#388e3c,color:#111;
    classDef host fill:#fff3e0,stroke:#ef6c00,color:#111,stroke-dasharray: 5 5;
    classDef stop fill:#ffebee,stroke:#c62828,color:#111;
    class P,V,VP,ROUTE,DC1,DC2,PLAN,STEP,MR,TB,RES,UM,DB,J,SR implemented;
    class H,BR,T,S,A,PV,VN,SH,DC,H5W,DISC,M,DA,TA,MB,TH,INT,HOST host;
    class STOP stop;
```

## What is implemented in this workspace

- The local runtime validates project profiles and task capsules, applies risk/data baselines and execution limits, executes caller-supplied workflow steps serially, supports a bounded 2-round read-only Design Council (`run_council` / `run_with_council`) requiring explicit `council_position` consensus and journal-bound 5W2H human-gate approvals, selects a configured backend by `model_profile`, brokers tool calls, validates results, and records metadata.
- Elevated/critical workflow steps assigned to Shiva or Parvati receive no prior-step results. Critical workflows that include both Vishnu and Shiva must resolve them to different provider/model identities before execution.
- Schemas, contract checks, usage-meter adapters, reporting scripts, the offline demo, and automated tests are present.
- Approval decisions use a trusted-service interface, but this workspace does not provide an authenticated human approval UI/channel.

## Host-dependent work and limits

- The Codex hook configuration exists, but live activation and complete event coverage have not been verified. Hooks record events; they do not enforce task permissions or sandbox access.
- The offline demo uses synthetic backend/tool behavior. It does not prove a real provider, tool, approval channel, filesystem boundary, or sandbox is securely integrated.
- Provider-side deadlines, OS isolation, secrets handling, process/network restrictions, safe filesystem access, monitoring, backups, and incident/recovery procedures require host/project integration and live verification.
- Model disclosure approval remains bound to each exact prepared request when configured. This is intentionally conservative; a project that approves a provider/data-class combination can configure a suitable policy with its human owner.
- Usage and spend analysis runs on demand. Spend thresholds do not stop or constrain routine agent runs.

## Diagram legend

- **Green solid nodes** are checks or orchestration mechanics implemented by the portable Python package.
- **Orange dashed nodes/edges** represent role behavior or integration that the caller/host must supply and verify.
- **Red nodes** show stop paths when validation, limits, or approval fail.
