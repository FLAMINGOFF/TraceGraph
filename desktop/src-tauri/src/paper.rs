//! Local interactive study report. Only bounded numeric lab fields and known
//! category identifiers enter this template. The renderer never writes HTML.
use serde_json::{json, Value};
use std::fmt::Write as FmtWrite;
use std::fs::OpenOptions;
use std::io::Write;

const BAD: &str = "INVALID_STUDY";
type Checked<T> = Result<T, &'static str>;

fn unit(value: &Value) -> Checked<f64> {
    value
        .as_f64()
        .filter(|v| (0.0..=1.0).contains(v))
        .ok_or(BAD)
}
fn integer(value: &Value) -> Checked<u64> {
    value.as_u64().filter(|v| *v < 1 << 31).ok_or(BAD)
}
fn metric(value: &Value) -> Checked<String> {
    if value.is_null() {
        return Ok("—".into());
    }
    Ok(format!("{:.4}", unit(value)?))
}
fn interval(value: &Value) -> Checked<String> {
    if value.is_null() {
        return Ok("—".into());
    }
    let [lo, hi] = value.as_array().ok_or(BAD)?.as_slice() else {
        return Err(BAD);
    };
    let (a, b) = (unit(lo)?, unit(hi)?);
    if a > b {
        return Err(BAD);
    }
    Ok(format!("{a:.4} – {b:.4}"))
}
fn name(id: &Value) -> Checked<&'static str> {
    Ok(match id.as_str().ok_or(BAD)? {
        "sage" => "GraphSAGE v3",
        "gat" => "GAT",
        "temporal" => "Temporal GNN",
        "autoencoder" => "Graph Autoencoder",
        "forest" => "Isolation Forest",
        "transformer" => "Graph Transformer",
        "sage4" => "GraphSAGE v4",
        "rgcn" => "R-GCN",
        "hgt" => "HGT",
        "tgn" => "TGN",
        "contrastive" => "Contrastive",
        "graphmae" => "GraphMAE",
        "ensemble" => "Ensemble",
        _ => return Err(BAD),
    })
}
fn plot(curve: &Value, roc: bool, zh: bool) -> Checked<String> {
    let rows = curve.as_array().ok_or(BAD)?;
    if rows.len() > 256 {
        return Err(BAD);
    }
    let (x, y) = if roc {
        ("FPR", "TPR")
    } else {
        ("Recall", "Precision")
    };
    let mut points = String::new();
    for pair in rows {
        let [a, b] = pair.as_array().ok_or(BAD)?.as_slice() else {
            return Err(BAD);
        };
        write!(
            &mut points,
            "{:.3},{:.3} ",
            45. + 320. * unit(a)?,
            198. - 180. * unit(b)?
        )
        .unwrap();
    }
    let mut svg = format!(
        r#"<svg role="img" aria-label="{y} / {x}" viewBox="0 0 390 246"><text x="205" y="238">{x}</text><text transform="translate(11 108) rotate(-90)">{y}</text>"#
    );
    for k in 0..=4 {
        let (left, top) = (45 + k * 80, 198 - k * 45);
        let pct = k * 25;
        write!(&mut svg,r#"<path d="M45 {top}h320 M{left} 18v180"/><text x="{left}" y="215">{pct}%</text><text x="29" y="{}">{pct}%</text>"#,top+4).unwrap();
    }
    if rows.is_empty() {
        let label = if zh {
            "无可用坐标"
        } else {
            "No plotted points"
        };
        write!(&mut svg, r#"<text x="205" y="100">{label}</text>"#).unwrap();
    } else {
        write!(&mut svg, r#"<polyline points="{points}"/>"#).unwrap();
    }
    svg.push_str("</svg>");
    Ok(svg)
}

fn render(input: &Value) -> Checked<String> {
    let zh = match input["language"].as_str() {
        Some("zh") => true,
        Some("en") => false,
        _ => return Err(BAD),
    };
    let rows = input["runs"].as_array().ok_or(BAD)?;
    if rows.is_empty() || rows.len() > 16 {
        return Err(BAD);
    }
    let t = |cn: &'static str, en: &'static str| if zh { cn } else { en };
    let mut page=format!(r#"<!DOCTYPE html><html lang="{}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>TraceGraph / {}</title><style>{}</style>
<body><div id="start">TRACEGRAPH　 /　04　 ·　 {}</div><h1>{}</h1><p>{}</p>"#,
        t("zh-CN","en"),t("合成图实验","Synthetic graphs"),include_str!("paper.css"),
        t("合成基准","SYNTHETIC BENCHMARK"),t("图模型对比研究","Comparing graph models"),
        t("同一组合成场景上的节点异常排序。点击模型跳转至曲线和置信区间。这些分数不能估计现实案件的检出率。",
          "Node novelty on the same synthetic scenarios. Select a model for its curves and intervals. These scores do not measure real incident detection."));
    write!(&mut page,r#"<input type="checkbox" id="counts"><label for="counts">{}</label><section><table><thead><tr><th>{}</th><th>Seed</th><th>Pctl</th>
<th class="measure">Precision</th><th class="measure">Recall</th><th class="measure">F1</th><th class="measure">Coverage</th>
<th class="count">TP</th><th class="count">FP</th><th class="count">FN</th><th class="count">TN</th></tr></thead><tbody>"#,
        t("切换到混淆矩阵","Show confusion matrices"),t("模型","Model")).unwrap();
    let mut pages = String::new();
    for (i, run) in rows.iter().enumerate() {
        let model = name(&run["id"])?;
        let pooled = &run["pooled"];
        let noise = integer(&run["corruption"])?;
        let (graphs, nodes) = (integer(&run["graphs"])?, integer(&run["nodes"])?);
        let (seed, percentile) = (integer(&run["seed"])?, integer(&run["percentile"])?);
        let threshold = run["threshold"]
            .as_f64()
            .filter(|v| (0.0..=100.0).contains(v))
            .ok_or(BAD)?;
        let serial = i + 1;
        write!(&mut page,r##"<tr><td><a href="#r{serial}">{serial:02}　{model}</a></td><td>{seed}</td><td>{percentile}</td>"##).unwrap();
        for col in ["precision", "recall", "f1", "coverage"] {
            let value = metric(&pooled[col])?;
            write!(&mut page, r#"<td class="measure">{value}</td>"#).unwrap();
        }
        for col in ["tp", "fp", "fn", "tn"] {
            write!(
                &mut page,
                r#"<td class="count">{}</td>"#,
                integer(&pooled[col])?
            )
            .unwrap();
        }
        page.push_str("</tr>");
        write!(&mut pages,r##"<article id="r{serial}"><a href="#start">↑ {}</a><h2>{serial:02}　{model}</h2>
<p>{graphs} {}　·　{nodes} {}　·　Seed {seed}　·　P{percentile}　·　{} {threshold:.3}　·　{} {noise}%</p>
<div class="pair"><figure><figcaption>ROC　 /　 AUC {}</figcaption>{}</figure>
<figure><figcaption>PR　 /　 AP {}</figcaption>{}</figure></div>
<details open><summary>{}</summary><div class="grid">"##,
            t("回到对比","Back to results"), t("张图","graphs"),t("个节点","nodes"),t("阈值","Threshold"),t("训练扰动","Training noise"),
            metric(&run["roc_auc"])?,plot(&run["roc"],true,zh)?,metric(&run["average_precision"])?,plot(&run["pr"],false,zh)?,
            t("按图重采样的 95% 区间","95% intervals by graph bootstrap")).unwrap();
        for (key, title) in [
            ("precision", "Precision"),
            ("recall", "Recall"),
            ("f1", "F1"),
            ("coverage", "Coverage"),
        ] {
            write!(
                &mut pages,
                "<div><b>{title}</b>{}</div>",
                interval(&run["confidence"][key])?
            )
            .unwrap();
        }
        write!(
            &mut pages,
            "</div></details><details><summary>{}</summary><div class=\"grid\">",
            t("丢边敏感性 · F1", "Edge-loss sensitivity · F1")
        )
        .unwrap();
        for (key, title) in [
            ("scheduled", t("固定移除 20%", "Fixed 20%")),
            ("random", t("随机移除 20%", "Random 20%")),
        ] {
            write!(
                &mut pages,
                "<div><b>{title}</b>{}</div>",
                metric(&run[key])?
            )
            .unwrap();
        }
        pages.push_str("</div></details></article>");
    }
    page.push_str("</tbody></table></section>");
    write!(&mut page,"<details><summary>{}</summary><p>{}</p></details>",
        t("实验方法与限制","Protocol and limitations"),
        t("图索引按固定训练、校准和测试集合生成，测试标签来自合成动作交换。Pctl 是校准分位。只有分数严格超过阈值才会提示。未评分样本影响覆盖率。空值显示为 —。原始数据和逐点结果可从实验室单独导出。此交互摘要未签名，不能独立证明结果来源。",
          "Training, calibration and test scenes are separate. Labels reflect synthetic action swaps. Pctl sets the calibration percentile. Only scores above the threshold are flagged. Abstentions reduce coverage. A dash denotes an undefined value. Export numeric results separately in the lab. This unsigned summary cannot establish provenance.")).unwrap();
    page.push_str(&pages);
    page.push_str("</body></html>");
    Ok(page)
}

pub fn dispatch(input: &Value) -> Result<Value, String> {
    let data = render(input)?;
    let Some(mut path) = rfd::FileDialog::new()
        .add_filter("HTML", &["html"])
        .set_file_name("TraceGraph-study.html")
        .save_file()
    else {
        return Ok(json!({"cancelled":true}));
    };
    path.set_extension("html");
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|_| "NEW_FILE_REQUIRED")?;
    file.write_all(data.as_bytes())
        .and_then(|_| file.sync_all())
        .map_err(|_| "SAVE_FAILED")?;
    Ok(json!({"ok":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_raw_text_in_report() {
        let mut input = json!({"language":"zh","runs":[{
            "id":"sage4","graphs":20,"nodes":200,"seed":321,"percentile":95,"threshold":60.3,
            "corruption":30,"roc":[[0,0],[0.5,0.7],[1,1]],"pr":[],
            "confidence":{"f1":[0.4,0.5]},
            "pooled":{"tp":30,"fp":7,"fn":6,"tn":157,"precision":0.75,"f1":0.8},
            "private":"<script>raw observation</script>"}]});
        let text = render(&input).unwrap();
        assert!(
            text.contains("GraphSAGE v4")
                && text.contains("0.4000 – 0.5000")
                && text.contains("0.8000")
        );
        assert!(!text.contains("raw observation") && !text.contains("<script"));
        input["runs"][0]["id"] = json!("<b>unknown</b>");
        assert!(render(&input).is_err());
        input["runs"][0]["id"] = json!("hgt");
        input["runs"][0]["roc"][1][1] = json!(4.5);
        assert!(render(&input).is_err());
        input["runs"][0]["roc"] = json!([]);
        input["runs"][0]["confidence"]["f1"] = json!([0.6, 0.2]);
        assert!(render(&input).is_err());
        assert!(render(&json!({"language":"en","runs":[]})).is_err());
    }
}
