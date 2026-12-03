# Sherpa

Sherpa turns a codebase into a graph you can ask questions of. It parses the code into entities, groups related entities into communities, writes an LLM summary for every community from the bottom up.

![Sherpa indexing its own repo](docs/sherpa.gif)

*Sherpa indexing its own repo: parse the code into entities, cluster them into communities, then summarise up to a single root.*

## How it works

1. **Parse.** Tree-sitter splits every file into entities (functions, classes, methods and variables). Python, JavaScript/TypeScript and Go are supported. Each entity gets a short LLM description.
2. **Find references.** Calls, inheritance and other references between entities are found with stack graphs for Python, falling back to language servers (pylsp, typescript-language-server, gopls). File and folder nodes are added as well.
3. **Cluster.** Leiden clustering groups entities that reference each other into communities.
4. **Summarise up.** Each community gets an LLM summary and is clustered again, level by level, until one root node describes the whole project. Entities and references are embedded for search.
5. **Query.** A Claude agent answers questions by searching entities (by embedding or keyword), walking parent and child summaries, following references and reading code. Conversations are kept so follow-up questions have context.
