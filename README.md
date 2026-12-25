<div align="center">

<img src="assets/hero.svg" alt="Pole2Page: from a cut line to a crew's pager" width="100%">

<br><br>

[![CI](https://img.shields.io/github/actions/workflow/status/TharunBabu-05/Pole2Page/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0d1117)](https://github.com/TharunBabu-05/Pole2Page/actions/workflows/ci.yml)
![AWS IoT Core](https://img.shields.io/badge/AWS%20IoT%20Core-MQTT-8C4FFF?style=for-the-badge&labelColor=0d1117)
![AWS Lambda](https://img.shields.io/badge/AWS%20Lambda-arm64-ED7100?style=for-the-badge&labelColor=0d1117)
![Amazon DynamoDB](https://img.shields.io/badge/Amazon%20DynamoDB-on%20demand-3B48CC?style=for-the-badge&labelColor=0d1117)
![Amazon Bedrock](https://img.shields.io/badge/Amazon%20Bedrock-tool%20use-01A88D?style=for-the-badge&labelColor=0d1117)
<br>
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white&labelColor=0d1117)
![ESP32](https://img.shields.io/badge/ESP32-firmware-E7352C?style=for-the-badge&logo=espressif&logoColor=white&labelColor=0d1117)
![AWS SAM](https://img.shields.io/badge/IaC-AWS%20SAM-22d3ee?style=for-the-badge&labelColor=0d1117)
[![License](https://img.shields.io/badge/License-MIT-ff9900?style=for-the-badge&labelColor=0d1117)](LICENSE)

**An ESP32 on a pole reports a line fault. A rules engine decides what it is and where. A Bedrock agent is asked only when<br>the rules are unsure, and a safety gate checks everything it drafts. Either way, the crew gets a page.**

[Demo](#-demo) · [The idea](#-the-idea) · [Architecture](#%EF%B8%8F-architecture) · [Safety gate](#%EF%B8%8F-the-safety-gate) · [Quick start](#-quick-start) · [Deploy](#%EF%B8%8F-deploy-on-aws) · [Roadmap](#%EF%B8%8F-roadmap)

</div>

<img src="assets/divider.svg" width="100%" alt="">

## 🎬 Demo

<div align="center">
<img src="assets/demo.gif" alt="Terminal demo: a main-line cut handled by rules alone, then an unclear case where a scripted stand-in for the model drafts and the safety gate accepts or rejects it" width="92%">
</div>

<sub>Every line is real output, recorded by <code>tools/make_assets.py</code>. In the second and third scenes the "model" is <b>a scripted stand-in</b> (<code>src/pole2page/scripted.py</code>), not a language model. It speaks the Bedrock tool-use protocol so that the agent loop and the safety gate can be run and shown without an AWS account. The scene with <code>scripted:unsafe</code> makes it write "the line is now safe", which the gate must reject.</sub>

## 💡 The idea

The sensor node of the [Grid Guard](https://github.com/TharunBabu-05/SIH-2025_Grid_Guard_website_-_ESP_code) prototype measures current and RC time on a model power line and decides, on the ESP32, whether the line is cut and at which pole. Pole2Page is the cloud half: how that fault reaches the people who must go and fix it.

Most readings need no intelligence. A known fault code at a known pole has one right message, and writing it should be instant, cheap and predictable. A language model earns its cost on the *unclear* cases: two faults at once, a phase that loses current while the node reports a healthy line, a code the firmware has never sent. So the design is a ladder, and each case is handled by the cheapest tier that is safe:

<img src="assets/ladder.svg" alt="The escalation ladder: debounce, one page per incident, rules for clear cases, an agent behind a budget and a safety gate for unclear ones, and the rules' message as the fallback for every failure" width="100%">

| Tier | When | Who writes the message |
| --- | --- | --- |
| **Rules** | The device code is known, the location exists and nothing contradicts it | A deterministic template. No model call, no delay |
| **Agent** | The case is unclear and the hourly budget allows it | A Bedrock model with read-only tools. Its draft is used only if it passes the gate |
| **Fallback** | The model is off, over budget, failed, or its draft was rejected | The rules' template, with the reason recorded on the incident |

In the simulator's nine scenarios the rules wrote 12 of the 17 pages and the other five were the unclear ones (a test checks this number).

<img src="assets/divider.svg" width="100%" alt="">

## 🏗️ Architecture

<img src="assets/architecture.svg" alt="Architecture: ESP32 to AWS IoT Core to a triage Lambda with DynamoDB state, an optional Bedrock agent behind a safety gate, and Amazon SNS for the page" width="100%">

```mermaid
sequenceDiagram
    autonumber
    participant N as ESP32 sensor node
    participant I as AWS IoT Core
    participant L as Lambda (triage)
    participant D as DynamoDB
    participant B as Amazon Bedrock
    participant S as Amazon SNS
    N->>I: publish pole2page/telemetry/gridguard-node-1 (TLS, own certificate)
    I-)L: rule: thing = topic(3), payload_b64 = encode(*)
    L->>L: validate, classify with rules
    L->>D: streak counter (one write)
    Note over L,D: 3 faulty readings in a row open an incident
    L->>D: claim the right to page (conditional write)
    alt rules are sure
        L->>L: template message
    else unclear and under budget
        L->>B: Converse with read-only tools
        B-->>L: tool calls, then submit_dispatch
        L->>L: safety gate checks the draft
    end
    L->>S: publish the page (rules' message if the draft failed)
    L->>D: store the page and how it was made
```

| Part | File | Job |
| --- | --- | --- |
| Telemetry | [`telemetry.py`](src/pole2page/telemetry.py) | Strict validation of the payload. The sender comes from the MQTT topic, never from the payload |
| Rules | [`faults.py`](src/pole2page/faults.py) | Fault codes, phase checks, voltage checks, locations, the template message |
| Line layout | [`topology.py`](src/pole2page/topology.py), [`topology.json`](src/pole2page/topology.json) | Feeders, poles, branches, sections and which node watches which feeder |
| Incidents | [`engine.py`](src/pole2page/engine.py), [`incidents.py`](src/pole2page/incidents.py) | Debounce, dedupe, flapping, resolve, one page per incident |
| State | [`store.py`](src/pole2page/store.py) | The same interface in memory (tests, simulator) and on DynamoDB |
| Agent | [`agent.py`](src/pole2page/agent.py) | Bedrock tool-use loop with four read-only tools and a hard cap on turns, tokens and time |
| Gate | [`gate.py`](src/pole2page/gate.py) | Rules that every model draft must pass before it can be sent |
| Triage | [`triage.py`](src/pole2page/triage.py) | Tier choice, budget, fallbacks, the page |
| Firmware | [`firmware/`](firmware/) | `pole2page_payload.h` and an ESP32 MQTT sketch for AWS IoT Core |
| Infrastructure | [`template.yaml`](template.yaml) | IoT policy and rule, Lambda, DynamoDB, SNS, least-privilege IAM |

## 🔌 What the rules know

The fault codes are the ones the Grid Guard firmware already reports (`MAIN_CUT_POLE3`, `BRANCH_CUT_B1` and so on). The location always comes from the rules, never from a model.

<img src="assets/line.svg" alt="Feeder F1 with a main line cut at P3: P4, P5 and B1 are likely without supply" width="100%">

| Device code | Meaning | Severity |
| --- | --- | --- |
| `MAIN_CUT_POLE3` | main line cut at P3 | critical |
| `MAIN_CUT_POLE4_BR_OFF` / `MAIN_CUT_POLE4_BR_ACTIVE` | main line cut at P4, branch off / still active | critical |
| `BRANCH_CUT_B1` | branch B1 cut | major |
| `BRANCH_OPEN_POLE5` | line end open at P5 | warning |
| `CUT_DETECTED` on channel 2 | section cut, section = pole − 1 | critical |
| any other code | unknown, asks for the agent | major |

Beyond the device codes, three phase checks run on every reading: a phase with no current while the others carry current (critical), a phase voltage outside the feeder's nominal range (warning, or major when it is more than 25 percent off), and a current imbalance above 40 percent (warning). Cases where the evidence disagrees, such as a phase that has lost current while the node reports a healthy line, are marked as needing more than rules.

### Not paging for noise

| Situation | What happens |
| --- | --- |
| One or two bad readings | Nothing. A fault must repeat 3 times in a row, and a healthy reading in between restarts the count |
| A fault that lasts an hour | One page. Further readings update the open incident |
| Five healthy readings after a fault | The incident resolves. For a major or critical one a notice says so and warns to confirm on site |
| A fault that clears and returns within 10 minutes | The same incident reopens quietly |
| It keeps returning (3 times) | One more page, because that pattern deserves a person's attention. After that, silence |

## 🛡️ The safety gate

The agent has no tool that changes anything. It can read the last readings, the line layout, the other open incidents and the history. It must end by calling `submit_dispatch`. Its draft is then checked by [`gate.py`](src/pole2page/gate.py), and any failure sends the rules' message instead.

| Rule | Example of a draft that is rejected |
| --- | --- |
| The location must be the one the rules found | the rules found P3, the draft says P1 |
| Severity may rise by one level, never fall | the rules said critical, the draft says info |
| Actions come from a fixed list and name real places | `open_breaker`, or a target `P9` |
| A major or critical fault must dispatch a crew | only `monitor` |
| No instruction to operate equipment | "open the breaker", "de-energize the feeder", "trip the recloser" |
| No claim that a line is safe or dead | "now safe to approach", "P4 is de-energized", "no hazard" |
| No invented poles, sections or branches | "check P9", "section 6" |
| Every number with a unit must come from the data | "line voltage reads 47 V" when no tool returned 47 |
| Plain text, 600 characters, no links or markup | a URL, a code fence, non-ASCII characters |

The text rules are patterns, so they are a net with holes, not a proof. Two things do not depend on them: the model cannot move the fault or lower its severity, and every page ends with a footer that the pipeline appends and nothing can alter:

```
SAFETY: treat every conductor as live until the control room confirms isolation.
```

When a draft is rejected the CLI says why, and the incident keeps the rejected draft for review:

```
safety gate: draft REJECTED, the rules' message is sent instead
  - safety claim: the text says the line is safe or dead: 'now safe'
```

<img src="assets/divider.svg" width="100%" alt="">

## 🚀 Quick start

No AWS account and no hardware needed. Everything below runs the same code as the Lambda function.

```powershell
git clone https://github.com/TharunBabu-05/Pole2Page.git
cd Pole2Page
python -m venv .venv
.venv\Scripts\python -m pip install -e . -r requirements-dev.txt
.venv\Scripts\p2p simulate main_cut_p3
.venv\Scripts\p2p simulate storm --model scripted
.venv\Scripts\python -m pytest
```

<details>
<summary>Linux and macOS</summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e . -r requirements-dev.txt
p2p simulate main_cut_p3
p2p simulate storm --model scripted
pytest
```

</details>

| Command | What it does |
| --- | --- |
| `p2p simulate <scenario\|all>` | Run a scenario through the whole pipeline. `--model none` (default), `scripted`, `scripted:<mode>` or `bedrock` |
| `p2p emit <scenario>` | Print the scenario's payloads as JSON lines, to replay or to publish to IoT Core |
| `p2p replay <file.jsonl>` | Feed saved payloads through the pipeline |
| `p2p classify <payload.json>` | Show what the rules make of one payload, and the message they would send |
| `p2p topology` | Check and print the line layout |

Scenarios: `main_cut_p3`, `branch_cut_b1`, `glitch`, `flapping`, `storm`, `second_fault`, `disagreement`, `unknown_code`, `overvoltage`. The scripted modes `invented_number`, `unsafe`, `switching`, `moved_location`, `low_severity`, `never_submits` and `fails` each make the stand-in misbehave in one way, so you can watch the gate or the fallback respond.

## ☁️ Deploy on AWS

Needs the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) and the [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html).

```powershell
sam build
sam deploy --guided --stack-name pole2page --region ap-south-1
```

Useful parameters (`sam deploy --guided` asks for them):

| Parameter | Default | Meaning |
| --- | --- | --- |
| `AlertEmail` | empty | Receives the pages. AWS sends a confirmation link to this address first |
| `EnableModel` | `true` | `false` grants no Bedrock permission and every page comes from the rules |
| `BedrockModelId` | `global.anthropic.claude-sonnet-5-6` | `global.amazon.nova-2-lite-v1:0` avoids the AWS Marketplace subscription that Claude needs |
| `ConfirmCount` / `ResolveCount` | 3 / 5 | Readings needed to open / resolve an incident |
| `ModelCallsPerHour` | 20 | Hard limit on agent runs. Beyond it, the rules send the page |

### Register a sensor node

The stack creates the device policy. Each node is a thing with its own certificate:

```powershell
$thing = "gridguard-node-1"
aws iot create-thing --thing-name $thing
$cert = aws iot create-keys-and-certificate --set-as-active `
  --certificate-pem-outfile "$thing.cert.pem" --public-key-outfile "$thing.public.key" `
  --private-key-outfile "$thing.private.key" --query certificateArn --output text
aws iot attach-policy --policy-name pole2page-device --target $cert
aws iot attach-thing-principal --thing-name $thing --principal $cert
aws iot describe-endpoint --endpoint-type iot:Data-ATS --query endpointAddress --output text
```

The policy lets a node connect only as itself and publish only to `pole2page/telemetry/<its own name>`, so the rule can trust the thing name that it takes from the topic. The thing name must also be listed under `things` in [`topology.json`](src/pole2page/topology.json) (edit it before `sam build`). Keep the key files out of git: `.gitignore` already excludes `*.pem`, `*.key` and `secrets.h`.

For the ESP32: install the PubSubClient library, copy `firmware/esp32_mqtt/secrets.h.example` to `secrets.h`, fill in the Wi-Fi details, the endpoint and the three PEM files, and upload `esp32_mqtt.ino`. With `DEMO_MODE 1` (the default) it generates healthy readings and a main-line cut at P3 every minute, so the whole path can be tried without sensors. For the real node, set it to 0 and fill `read_sample()` from the Grid Guard sender code.

### Try it without a device

```powershell
$endpoint = aws iot describe-endpoint --endpoint-type iot:Data-ATS --query endpointAddress --output text
p2p emit main_cut_p3 | ForEach-Object {
  aws iot-data publish --endpoint-url "https://$endpoint" --topic pole2page/telemetry/gridguard-node-1 `
    --cli-binary-format raw-in-base64-out --payload $_
}
aws logs tail /aws/lambda/pole2page-triage --follow --region ap-south-1
```

### A real run on AWS

The stack was deployed to `ap-south-1` with `EnableModel=false` on 25 Dec 2026, and [`tools/publish_to_iot.py`](tools/publish_to_iot.py) published the `main_cut_p3` scenario (26 readings) to `pole2page/telemetry/gridguard-node-1` through the IoT Core data plane. The topic rule, the Lambda function, DynamoDB and SNS all took part. It ran with the same 26 readings as `p2p simulate main_cut_p3`, and the cloud and the simulator agreed:

| | `p2p simulate` | On AWS, 1 reading per second |
| --- | --- | --- |
| First fault reading | 7 | 7 |
| Incident opened and paged | reading 9 | reading 9 |
| Resolved | reading 23 | reading 23 |
| Page text | `[CRITICAL] F1: main line cut at P3`, likely without supply P4, P5, B1 | the same text, stored on the incident with its SNS message id |

What the first attempt showed: at one reading every 0.4 seconds, several Lambda environments started at once, and healthy readings 4 to 6 were processed after faulty readings 8 to 10. The page went out at reading 13 instead of 9. The debounce works in arrival order, not in `seq` order, so a late healthy reading can restart the count. At the real sensor rate of one per second this did not happen again, but it is a limit of the design.

What this run did not test: a device certificate and the device policy (the publish used my own credentials), an email subscriber on the SNS topic (the publish returned a message id, and nothing received it), the model path (Bedrock was not available on the account), and an ESP32.

### Security and cost

- The device policy uses the `iot:Connection.Thing.ThingName` variable. The rule hands the payload to Lambda as base64 next to the topic's thing name, so nothing a device writes can replace its identity.
- Every field of a payload is validated, unknown fields are rejected, and identifiers must match completely (a name that ends in a newline is refused).
- The function can read and write one table, publish to one topic and invoke one model (and nothing else). With `EnableModel=false` it cannot call Bedrock at all.
- A page is claimed with a conditional write, so concurrent Lambda invocations cannot page twice. A claim left by an invocation that died can be retaken after five minutes, and a failed page is retried by the next faulty reading, up to three attempts.
- The agent is capped at 6 turns, 90 seconds and 40,000 tokens, and the number of runs per hour is capped too. Readings expire after 3 days, archived incidents after 90.
- The SNS topic is not encrypted at rest. If you need that, add `KmsMasterKeyId` and give the function `kms:GenerateDataKey` and `kms:Decrypt`.
- IoT Core, Lambda, DynamoDB and SNS usage for one sensor node is small. The model is the only variable cost, and each incident stores the token counts it used. Set an [AWS Budgets](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-create.html) alert before you experiment.

<details>
<summary>Clean up</summary>

```powershell
aws iot update-certificate --certificate-id <id> --new-status INACTIVE
sam delete --stack-name pole2page --region ap-south-1
```

</details>

<img src="assets/divider.svg" width="100%" alt="">

## 🧪 Tests

```powershell
.venv\Scripts\python -m pytest
```

CI runs the suite and `cfn-lint` on every push. The 354 tests cover:

- payload validation: types, ranges, unknown fields, hostile names, and the IoT rule's event shape
- every fault code the firmware reports, the phase checks, and the ordering of observations
- the whole pipeline, run against **both** the in-memory store and the DynamoDB store through a fake DynamoDB that validates every request against botocore's real DynamoDB model and rejects reserved words and unused expression values
- debounce, dedupe, flapping, cooldown, resolve, and a failed notification service
- the agent loop: reasoning blocks replayed unchanged, a result for every tool use, tool errors the model can recover from, turn, token and time limits
- the gate, rule by rule, with texts that must be rejected and wording that must not be
- the firmware library, compiled with `gcc -Werror` and run: its output is fed to the cloud's validator, and the ESP32 sketch is compiled against a stub of the Arduino API
- **mutation checks**: each of these changes to the code makes the tests fail: letting a draft move the fault, lowering the severity, allowing switching instructions, invented numbers or invented poles, sending a draft the gate rejected, removing the debounce, removing the atomic claim, and letting a name end in a newline

## 🗺️ Roadmap

- [x] Telemetry validation, rules, incidents, and the debounce and dedupe logic
- [x] DynamoDB store with an atomic page claim and recovery of stale claims
- [x] Bedrock tool-use agent with a budget, and the safety gate
- [x] Simulator with nine scenarios, and a scripted stand-in model
- [x] ESP32 payload library and MQTT sketch, tested against the cloud's validator
- [x] A deployment to a real AWS account, with simulated messages through IoT Core
- [ ] A real message from a real ESP32, with its own certificate
- [ ] Live Bedrock runs on the unclear scenarios, with the gate's rejection rate for Claude and Nova side by side
- [ ] Acknowledgement: a crew replies and the incident stops repeating, an unacknowledged page escalates
- [ ] A map or dashboard of open incidents (the incident table already has what it needs)

## ⚠️ Limitations

- Deployed once, without the model and without hardware. The IoT rule, Lambda, DynamoDB and SNS ran for real (see "A real run on AWS"), but the device policy and certificate path, an SNS subscriber and a real ESP32 did not. Debounce counts readings in arrival order, so out-of-order delivery can delay a page.
- The Bedrock path has only been run with the scripted stand-in and with offline request validation, so there are no real figures for how often a real model passes the gate.
- The Grid Guard feeder is a **lab-scale model** (12 to 20 V, sections of half a metre). The topology, thresholds and units are configurable, but nothing here has been tested on a real distribution line, and it must not be used to decide anything about live equipment.
- The gate's text rules are patterns. They catch the phrasings in the tests and will miss others. That is why the fault location, the severity floor and the safety footer do not depend on them.
- There is no acknowledgement or escalation: the page is sent once. Delivery depends on SNS and on the subscriber's phone.
- One sensor node is described per feeder in the sample topology. Several nodes on one feeder work in the code, but the rules treat each node's readings separately.

## 📁 Project layout

```
src/pole2page/
├── telemetry.py   payload validation, IoT rule event decoding
├── topology.py    feeders, poles, branches    topology.json  the Grid Guard lab feeder
├── faults.py      fault codes, phase checks, template message
├── incidents.py   the incident record
├── engine.py      debounce, dedupe, flapping, resolve, claim and page
├── triage.py      tier choice, budget, fallbacks
├── agent.py       Bedrock tool-use loop and its read-only tools
├── gate.py        the safety gate
├── store.py       MemoryStore and DynamoStore
├── notify.py      SNS and console notifiers, the safety footer
├── handler.py     Lambda entry point
├── sim.py         scenarios built on the firmware's codes
├── scripted.py    a scripted stand-in for a model, for demos and tests
└── cli.py         p2p simulate | emit | replay | classify | topology
firmware/          pole2page_payload.h and the ESP32 MQTT sketch
tests/             pytest suite and a C harness for the firmware library
tools/             make_assets.py regenerates the images in assets/
template.yaml      AWS SAM template
```

## 📄 License

[MIT](LICENSE) © 2026 Tharun Babu

<img src="assets/footer.svg" width="100%" alt="Rules first, the model when needed, the page always">
