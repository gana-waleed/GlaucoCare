"""Build docs/api-contracts/contract.html: the contract as one page that opens with a double click.

    python tools/build_contract_html.py

The page embeds openapi.yaml with each sample file placed next to the request
or response it belongs to. The viewer itself (Swagger UI) loads from a CDN,
so the page needs internet. "Try it out" is switched off: there is no server
behind this contract yet.
"""
import json
import os

import yaml

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
C = os.path.abspath(os.path.join(ROOT, "..", "docs", "api-contracts"))
spec = yaml.safe_load(open(os.path.join(C, "openapi.yaml"), encoding="utf-8"))
count = 0


def inject(node):
    """Replace every x-mock file name with the file's content as the example."""
    global count
    if isinstance(node, dict):
        if "x-mock" in node:
            node["example"] = json.load(open(os.path.join(C, "mocks", node.pop("x-mock")), encoding="utf-8"))
            count += 1
        for v in node.values():
            inject(v)
    elif isinstance(node, list):
        for v in node:
            inject(v)


inject(spec)
data = json.dumps(spec, ensure_ascii=False).replace("</", "<\\/")
VER = "5.17.14"
# Fingerprints of the two Swagger UI files of exactly this version (sha384, the same on unpkg and jsDelivr).
# The browser refuses a file that does not match. Change them together with VER.
CSS_SRI = "sha384-wxLW6kwyHktdDGr6Pv1zgm/VGJh99lfUbzSn6HNHBENZlCN7W602k9VkGdxuFvPn"
JS_SRI = "sha384-wmyclcVGX/WhUkdkATwhaK1X1JtiNrr2EoYJ+diV3vj4v6OC5yCeSu+yW13SYJep"
html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GlaucoCare API contract {spec['info']['version']}</title>
<link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@{VER}/swagger-ui.css" integrity="{CSS_SRI}" crossorigin="anonymous">
<style>
  body {{ margin: 0; background: #fafafa; }}
  .note {{ font: 14px/1.5 system-ui, sans-serif; background: #fff8e1; border-bottom: 1px solid #e6d9a8;
           padding: 10px 20px; color: #4a3f10; }}
  #fallback {{ font: 15px/1.6 system-ui, sans-serif; padding: 24px; max-width: 720px; }}
</style>
</head>
<body>
<div class="note"><b>Draft {spec['info']['version']}, proposed.</b> Nothing here is implemented yet, so
"Try it out" is switched off. All examples are invented sample data. Read API_CONTRACT.md for the flows
and the six assumptions that still need the team's answer.</div>
<div id="ui"><div id="fallback">The viewer could not load (it needs internet).
Open <code>openapi.yaml</code> and <code>API_CONTRACT.md</code> instead.</div></div>
<script id="spec" type="application/json">{data}</script>
<script src="https://unpkg.com/swagger-ui-dist@{VER}/swagger-ui-bundle.js" integrity="{JS_SRI}" crossorigin="anonymous"></script>
<script>
  if (window.SwaggerUIBundle) {{
    SwaggerUIBundle({{
      spec: JSON.parse(document.getElementById('spec').textContent),
      dom_id: '#ui',
      supportedSubmitMethods: [],
      defaultModelsExpandDepth: 0,
      docExpansion: 'list',
      tagsSorter: (a, b) => 0
    }});
  }}
</script>
</body>
</html>
"""
out = os.path.join(C, "contract.html")
open(out, "w", encoding="utf-8", newline="\n").write(html)
print(f"{out}: {os.path.getsize(out) // 1024} KB, {count} examples embedded")
