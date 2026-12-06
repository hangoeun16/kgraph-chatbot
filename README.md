# KGraph Chatbot

A chatbot that remembers the characters of a story, how they are related, and when each fact is true in the story.
I was motivated to do this because one of my hobbies is storytelling ping-pong with ChatGPT, and one of its noticeable
drawbacks was that GPT tended to forget the family relationships that were built through the chat. To resolve that
issue, I first wanted a chatbot that shows a family tree next to the chat. While doing the research, I realised that
the graph I saved to draw the family tree could also be used as external memory for the chatbot. That broadened the
use of the graph and eventually became this project.

I started this project in September 2025 for exactly that reason. To be honest, since then GPT has largely stopped
making that kind of obvious mistake: within a conversation it no longer forgets who is married to whom or whose child
is whose. Where the latest models still slip, as of December 2026, is story time. In one of my stories, a talking
Cavalier King Charles Spaniel calls a man named Oliver "uncle" early on and "dad" later in the story. When I take the
story back to the early days, the model still has the dog call Oliver "dad". Tying every fact to the point in the
story where it becomes true, and asking instead of guessing, is where this project still adds something.

<!-- TODO: demo GIF -->

### What it does

- Chat with GPT-4o (configurable) about a story you are building
- Extracts people, family relationships and personal attributes from plain story text
- Stores every fact with the story time it is valid for, so the story can move back and forth in time
- Infers relationships between any two people (grandparents, aunts and uncles, cousins, in-laws) from what was said
- Asks the user instead of guessing when something is ambiguous or contradictory
- Visualises a hierarchical family tree
- Moderates input using OpenAI's Moderation API

### Features

- **Family extraction**: One structured-output call per message extracts relations, unnamed children, namings,
  attributes and time shifts.
- **Story time**: Every fact is valid from one story event to another. Go back to the honeymoon and the children do
  not exist yet; come back and they are there again.
- **Relations as paths**: Any family relation is written as a path of four steps (`parent`, `child`, `spouse`,
  `sibling`), e.g. grandmother = `parent, parent`, aunt = `parent, sibling`, cousin = `parent, sibling, child`.
  Kinship terms, generation gaps and inferred relationships are computed from these paths instead of a hardcoded list.
- **Placeholder naming**: "They have 3 kids" creates three unnamed children; "the oldest is Mia" names the first one
  later. No parent or child is ever invented just to complete the tree.
- **Clarification instead of guessing**: A second "Kim" whose details contradict the first, "Kim" vs. "Kim Lee",
  an age that changes without time passing, or two children claimed as the first-born all lead to a question.
  Nothing is saved until the user answers.
- **Family tree**: Generations are computed first, ELK.js only orders people within a generation, and D3.js draws
  the tree with genealogy-style connectors. Click the tree button to see it.
- **Content safety**: Filters inappropriate content before processing.

### Files
Directory structure:
```
kgraph-chatbot/
├── kgraph/
│   ├── app.py: FastAPI web app hosting the page and the chat stream
│   ├── chat.py: one chat session (moderation → extraction → plan → question or save → reply)
│   ├── llm.py: structured extraction, streaming reply and moderation calls
│   ├── apply.py: plans a message on a copy of the story and commits it at once
│   ├── identity.py: decides whether a name is an existing person, a new person, or a question
│   ├── relations.py: relation paths (inverse, generation gap, kinship terms)
│   ├── reasoning.py: relationship between any two people by composing paths
│   ├── context.py: question wording and the story context given to the reply
│   ├── tree.py: generations and layout data for the family tree
│   ├── model.py / timeline.py / schema.py: data model, story time, extraction schema
│   └── templates/index.html: UI of the chatbot and the family tree
├── tests/: 135 tests that run without network access
├── v0/: the original Flask + NetworkX prototype
└── README.md: description of the program
```

### Set up

1. Set the OpenAI API key
```
cp .env.example .env
```
Then put your key after `OPENAI_API_KEY=` in `.env`.

2. Set a virtual environment (recommended, to avoid package version issues)
```
python -m venv venv_name
source venv_name/bin/activate
```

3. Install required packages
```
pip install -r requirements-dev.txt
```

4. Run it
```
set -a; source .env; set +a
uvicorn kgraph.app:app --reload
```
Then open http://127.0.0.1:8000. Run the tests with `python -m pytest tests -q`.

### Why I rebuilt it (again)

**v0 (NetworkX).** I chose NetworkX because, among the graph structures I knew, it seemed closest to the
nature of a family tree: people as nodes and relationships as edges, so the shape of the data intuitively matched
the shape of a family. Family inference was done by heavy prompting: the prompts told the model how to derive
grandparents, siblings and aunts or uncles, and several extraction prompts ran for every message. It was slow, and
possibly because of that, the app sometimes broke after being open for a while. Placeholders were the weakest part:
node IDs were built from names, so when an unnamed child was renamed, the next message about that child created a
second, half-connected node. The relationship view drew every relation as edges in both directions, which made the
graph hard to read.

**Neo4j version.** I moved inference to multi-hop Cypher queries, which made it much faster, and simplified the
visualisation into a vertical, top-down structure that looks like a real family tree. People got UUIDs, facts got
story-time versions, and the bot started asking when it was unsure. But the code became complex and split into many
layers (about 12,600 lines), each with its own special cases, so it sometimes got even easy cases wrong. It also
stopped using what the language model is actually good at: every kind of relation and phrasing had to be anticipated
in code.

**v1.** This version puts each part where it is strongest. The language model reads the story: one structured call
turns free-form phrasing into relation paths (`parent`, `child`, `spouse`, `sibling`), so "her husband's younger
sister" does not need its own rule. Code keeps the graph consistent: one resolver decides who a name refers to, a
message is planned on a copy and either asks a question or is saved at once, and relationships, generations and the
tree are computed from the paths. Because a story graph is small and the inference now composes paths directly, a
separate database was no longer needed. The result keeps the Neo4j version's guarantees and its top-down tree in
about 1,300 lines of Python. The full Neo4j version is kept on the `legacy-neo4j` branch.

### Tried attempts that are not in the final version

1. Heavy prompt engineering (v0)
I used multiple layers of prompts to flag input, extract family triples, extract other relations and extract
attributes separately. It made the program so heavy that even a response to "hi" took more than a minute.
v1 uses a single structured extraction call per message.

2. Semantic search with ChromaDB (v0)
It produced accurate responses, but I could not solve a ChromaDB cache issue, and storing information twice was
inefficient.

3. Other UI layouts (v0)
I tried a separate page for the graph and a side-by-side layout. Showing the tree only when the user asks for it
turned out to be the most convenient.

4. Hierarchical family tree (v0)
Visualisation packages either could not draw a top-down family tree or required complete generation information,
which placeholders do not have. A "generation" attribute counted from the first person broke when that person had no
family, when aunts and parents had to share a generation, or when separate families merged. v1 solves this by
computing generations from the generation gap of every relation path before layout, so ancestors are always above
descendants and an unknown middle generation still leaves a two-row gap.

5. Many extraction passes and layered special cases (Neo4j version)
Extraction ran several passes plus a completeness review, and identity decisions were patched in several layers.
Both added code and latency without making easy cases reliable, and were replaced by one extraction call and one
resolver.

### Remaining issues and future plan

1. Extraction quality
The test suite uses a fake model; live testing has been manual. I would like to build a set of story scripts with
expected graphs, measure extraction accuracy, and compare against plain GPT on the same scripts, especially on
timeline jumps like the Oliver example above.

2. Story time
While the story is at a past event, new facts are attached to that event. Inserting a new event between two existing
events is not supported yet. A relation that replaces another over time (Oliver going from "uncle" to "dad") is not
closed automatically yet; both stay true from the point they were stated.

3. Family model
Siblings are treated as full siblings; half-siblings and step-families are not modelled yet.

4. One question at a time
When a message needs several clarifications, they are asked one by one.

5. Visualising the nodes and edges used for each answer
This idea stemmed from the arXiv paper "AgentiGraph: An interactive knowledge graph platform for LLM-based chatbots
utilizing private data." Showing which facts a response relied on could add credibility and make the user more engaged.

6. Chat-inside-chat
I plan to let the user talk directly with a character built in the story. If the user said "Kim is married to Jim"
and "Kim likes chocolate," the user could chat with that Kim, and anything new learned in that side chat would be
added to the graph.

7. Local, single-user demo
Stories are saved as JSON files per browser session. A multi-user deployment would need real storage and accounts.
