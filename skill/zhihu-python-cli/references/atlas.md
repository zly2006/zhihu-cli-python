# Knowledge atlas semantics

## Report integrity rules

- Make every advertised interaction produce an obvious, testable change. A legend toggle must hide its marks and their density layer; clicking a point must pin readable detail instead of relying only on hover.
- A report described as growth must default to multiple comparable periods, show the same measures for every period, and label partial years. A single-year activity plot is not a growth report.
- Derive topic groups from the current user's data or accept user-supplied groups. Never assign everyone to a fixed personal keyword taxonomy.
- Separate creation coverage from best-effort favorite history. State request caps, unavailable items, and whether input coverage is complete in both machine output and the visual.
- Keep semantic work in the Agent. Deterministic scripts may collect, validate, aggregate numeric fields, and render Agent-provided assignments; they must not invent topic taxonomies through keyword lists, tokenization, or clustering unless the user explicitly requests that algorithmic method.
- Validate Agent-generated categories against the actual dataset before rendering. Do not turn unstable machine groupings into claims about personal growth.

The atlas is a mirrored time plot, not a similarity model.

- Horizontal position: favorite time for input; creation time for output.
- Upper half: saved input from either recent favorites or explicitly requested collection traversal.
- Lower half: answers, pins, articles, and other creations.
- Vertical bands: themes assigned by the Agent after reading the current dataset. Treat them as an interpretive model and state ambiguous boundaries.
- Input circles: equal size because source popularity is not evidence of personal importance.
- Output size: logarithmic current likes + comments + favorites. These are current totals, not engagement earned only during the selected year.
- Output shapes: diamond answer, circle pin, square article.
- Pale circles: annual series density; they do not encode quality.
- Clicking a point pins its title, metrics, theme, and original link. Clicking a year focuses that year's points and Agent-written note. Clicking a legend item hides both its points and density marks.
- On narrow screens, preserve the topic ordering in a compact text key even when full SVG lane labels are hidden.

When presenting conclusions, distinguish breadth of saved input from concentration of created output. Mention endpoint limits and classification uncertainty. Do not reproduce every private title in the prose.
