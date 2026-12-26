"""Native tables and scored-subset ROC / precision-recall plots."""
import csv
from io import StringIO

COLUMNS = ("profile", "model", "graphs", "scored", "observed", "coverage", "precision", "recall",
           "f1", "false_positive_rate", "mcc_scored", "roc_auc", "average_precision", "paired_p")


def rows(data):
    for profile, entry in data["holdout"].items():
        for name, row in entry["models"].items():
            yield [profile, name, *(row[k] for k in COLUMNS[2:-1]), (row.get("paired_incumbent") or {}).get("p")]


def table(data, latex=False):
    if not latex:
        stream = StringIO()
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(rows(data))
        return stream.getvalue().rstrip("\n")
    def fmt(v):
        if isinstance(v, float):
            return f"{v:.4f}"
        return "--" if v is None else str(v)
    result = [r"\begin{tabular}{llrrrrrr}", r"Source & Model & Groups & Coverage & F1 & FPR & AUROC & AP \\",
              r"\hline"]
    for row in rows(data):
        result.append(" & ".join(fmt(row[i]) for i in (0, 1, 2, 5, 8, 9, 11, 12)) + r" \\")
    return "\n".join([*result, r"\end{tabular}"])


def svg(data):
    """Each row has its own labels, so no inter-dataset pooling occurs."""
    charts = [(p, name, r) for p, entry in data["holdout"].items() for name, r in entry["models"].items()]
    height = 60+len(charts)*165
    title = "Synthetic" if data["synthetic"] else "Local slices"
    nodes = [f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="{height}" viewBox="0 0 800 {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="sans-serif" fill="#162f4c" font-size="14">',
             f'<text x="20" y="24" font-weight="bold">{title} · Scored and labelled observations only</text>',
             '<text x="230" y="45">ROC · false positive rate / recall</text>',
             '<text x="520" y="45">PR · recall / precision</text>']
    for j, (profile, name, row) in enumerate(charts):
        y = j*165+62
        nodes.append(f'<text x="20" y="{y+48}">{profile}</text>')
        nodes.append(f'<text x="20" y="{y+70}" font-weight="bold">{name}</text>')
        for x, metric, color in [(230, "roc", "#245895"), (520, "pr", "#107364")]:
            nodes.append(f'<rect x="{x}" y="{y}" width="238" height="120" stroke="#c4ced9" fill="#f4f8fd"/>')
            nodes.append(f'<text x="{x-16}" y="{y+8}">1</text><text x="{x-15}" y="{y+132}">0</text>')
            nodes.append(f'<text x="{x+234}" y="{y+136}">1</text>')
            points = " ".join(f"{x+238*a:.2f},{y+120*(1-b):.2f}" for a, b in row[metric])
            if points:
                nodes.append(f'<polyline points="{points}" stroke="{color}" stroke-width="2" fill="none"/>')
            else:
                nodes.append(f'<text x="{x+38}" y="{y+64}">Insufficient labels</text>')
    return "\n".join([*nodes, "</g></svg>"])
