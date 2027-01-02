/**
 * Client-side structural & semantic validators mirroring backend
 * `src/plugins/tournament/domain/schema.py` and `scoring.py`.
 *
 * Each issue includes exact visual navigation coordinates (step / game / stage /
 * track / pool game / field path) so RuleSchemaEditor can highlight the exact
 * input and jump directly to it.
 */

export type ValidationSeverity = "error" | "warning";

export interface RuleValidationIssue {
  id: string;
  severity: ValidationSeverity;
  step: 0 | 1 | 2 | 3;
  path: string;
  location: string;
  message: string;
  gameIdx?: number;
  stageIdx?: number;
  trackId?: string;
  poolGameId?: string;
}

const KEY_RE = /^[a-z][a-z0-9_]{0,31}$/;
const NUMERIC_FIELD_TYPES = new Set(["number", "integer"]);
const FORMULA_RAW_FIELD_TYPES = new Set(["number", "integer", "boolean"]);
const FORMULA_BUILTINS = new Set([
  "min",
  "max",
  "abs",
  "round",
  "floor",
  "ceil",
  "if",
  "else",
  "and",
  "or",
  "not",
  "True",
  "False",
]);
const TEAM_FORMULA_ALLOWED_VARS = new Set([
  "member_sum",
  "member_avg",
  "member_max",
  "best_per_task_sum",
  "member_count",
]);

function checkFormulaExpression(expr: string, allowedVars: Set<string>): string | null {
  let depth = 0;
  for (const ch of expr) {
    if (ch === "(") depth += 1;
    else if (ch === ")") {
      depth -= 1;
      if (depth < 0) return "公式括号不匹配（多出右括号）";
    }
  }
  if (depth !== 0) return "公式括号不匹配（缺少右括号）";

  const unknown: string[] = [];
  const matches = expr.match(/\b[A-Za-z_][A-Za-z0-9_]*\b/g) || [];
  for (const ident of matches) {
    if (FORMULA_BUILTINS.has(ident) || allowedVars.has(ident)) continue;
    if (!unknown.includes(ident)) unknown.push(ident);
  }
  if (unknown.length > 0) {
    const avail = Array.from(allowedVars);
    const hint = avail.length > 0 ? `（当前可用变量：${avail.join("、")}）` : "（当前无可用数值变量）";
    return `公式引用了未声明的变量：${unknown.join("、")}${hint}`;
  }
  return null;
}

function isValidJacketUrl(url: unknown): boolean {
  if (url === null || url === undefined || url === "") return true;
  if (typeof url !== "string") return false;
  if (url.startsWith("http://") || url.startsWith("https://")) return true;
  if (url.startsWith("/") && !url.startsWith("//")) return true;
  return false;
}

function trimStr(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function isFiniteNum(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function validateRuleSpec(rawSpec: any): RuleValidationIssue[] {
  const issues: RuleValidationIssue[] = [];
  const push = (
    severity: ValidationSeverity,
    step: 0 | 1 | 2 | 3,
    path: string,
    location: string,
    message: string,
    extra: Partial<Pick<RuleValidationIssue, "gameIdx" | "stageIdx" | "trackId" | "poolGameId">> = {},
  ) => {
    issues.push({
      id: `${severity}:${path}:${issues.length}`,
      severity,
      step,
      path,
      location,
      message,
      ...extra,
    });
  };

  const spec = rawSpec && typeof rawSpec === "object" ? rawSpec : {};
  const allowedTopKeys = new Set([
    "schema_version",
    "participation",
    "games",
    "tracks",
    "stages",
    "leaderboards",
  ]);
  if (spec.schema_version !== undefined && spec.schema_version !== 1) {
    push(
      "error",
      0,
      "schema_version",
      "顶层规则结构",
      `schema_version 必须为 1（当前为 ${String(spec.schema_version)}）`,
    );
  }
  const extraTopKeys = Object.keys(spec).filter((k) => !allowedTopKeys.has(k));
  if (extraTopKeys.length > 0) {
    push(
      "error",
      0,
      "extra_fields",
      "顶层规则结构",
      `存在未声明的顶层字段：${extraTopKeys.join("、")}`,
    );
  }
  if (Array.isArray(spec.tracks) && spec.tracks.length === 0) {
    push("error", 2, "tracks", "步骤 3 · 阶段与曲池", "至少需要配置 1 条赛道");
  }
  const participation = spec.participation || {};
  const games: any[] = Array.isArray(spec.games) ? spec.games : [];
  const tracks: any[] = Array.isArray(spec.tracks) ? spec.tracks : [];
  const stages: any[] = Array.isArray(spec.stages) ? spec.stages : [];
  const leaderboards: any[] = Array.isArray(spec.leaderboards) ? spec.leaderboards : [];

  // ── Step 0: Participation ─────────────────────────────────────
  const teamMin = participation.team_min_size ?? 1;
  const teamMax = participation.team_max_size ?? 4;
  if (!Number.isInteger(teamMin) || teamMin < 1) {
    push("error", 0, "participation.team_min_size", "步骤 1 · 参赛方式", "每队最少人数必须是 ≥ 1 的整数");
  }
  if (!Number.isInteger(teamMax) || teamMax < 1) {
    push("error", 0, "participation.team_max_size", "步骤 1 · 参赛方式", "每队最多人数必须是 ≥ 1 的整数");
  } else if (Number.isInteger(teamMin) && teamMin > teamMax) {
    push(
      "error",
      0,
      "participation.team_max_size",
      "步骤 1 · 参赛方式",
      `每队最少人数（${teamMin}）不能大于最多人数（${teamMax}）`,
    );
  }

  // ── Step 1: Games, Input Fields & Scoring ─────────────────────
  if (games.length === 0) {
    push("error", 1, "games", "步骤 2 · 游戏与计分", "至少需要配置 1 款参赛游戏");
  }

  const gameIdCount = new Map<string, number>();
  for (const g of games) {
    const gid = trimStr(g?.game_id);
    if (gid) gameIdCount.set(gid, (gameIdCount.get(gid) || 0) + 1);
  }
  const validGameIds = new Set(gameIdCount.keys());

  games.forEach((game, gIdx) => {
    const gid = trimStr(game?.game_id);
    const gLabel = trimStr(game?.name) || gid || `游戏 #${gIdx + 1}`;
    const gLoc = `步骤 2 · 游戏「${gLabel}」`;

    if (!gid) {
      push("error", 1, `games[${gIdx}].game_id`, gLoc, "游戏 ID 不能为空", { gameIdx: gIdx });
    } else if ((gameIdCount.get(gid) || 0) > 1) {
      push("error", 1, `games[${gIdx}].game_id`, gLoc, `游戏 ID「${gid}」重复，请保持唯一`, {
        gameIdx: gIdx,
      });
    }
    if (!trimStr(game?.name)) {
      push("error", 1, `games[${gIdx}].name`, gLoc, "游戏显示名不能为空", { gameIdx: gIdx });
    }

    const inputFields: any[] = Array.isArray(game?.input_fields) ? game.input_fields : [];
    if (inputFields.length === 0) {
      push("error", 1, `games[${gIdx}].input_fields`, gLoc, "至少需要配置 1 个录分输入字段", {
        gameIdx: gIdx,
      });
    }

    const fieldKeyCount = new Map<string, number>();
    for (const f of inputFields) {
      const fk = trimStr(f?.key);
      if (fk) fieldKeyCount.set(fk, (fieldKeyCount.get(fk) || 0) + 1);
    }
    const fieldsByKey = new Map<string, any>();

    inputFields.forEach((f, fIdx) => {
      const fKey = typeof f?.key === "string" ? f.key : "";
      const fLoc = `${gLoc} · 录入字段 #${fIdx + 1}`;
      if (!fKey.trim()) {
        push("error", 1, `games[${gIdx}].input_fields[${fIdx}].key`, fLoc, "字段键名不能为空", {
          gameIdx: gIdx,
        });
      } else if (!KEY_RE.test(fKey)) {
        push(
          "error",
          1,
          `games[${gIdx}].input_fields[${fIdx}].key`,
          fLoc,
          `字段键名「${fKey}」格式非法：必须以小写英文字母开头，仅含小写字母、数字和下划线（≤32 字符）`,
          { gameIdx: gIdx },
        );
      } else if ((fieldKeyCount.get(fKey) || 0) > 1) {
        push(
          "error",
          1,
          `games[${gIdx}].input_fields[${fIdx}].key`,
          fLoc,
          `字段键名「${fKey}」在同一游戏内重复`,
          { gameIdx: gIdx },
        );
      } else {
        fieldsByKey.set(fKey, f);
      }

      if (!trimStr(f?.label)) {
        push(
          "error",
          1,
          `games[${gIdx}].input_fields[${fIdx}].label`,
          fLoc,
          "字段中文显示名不能为空",
          { gameIdx: gIdx },
        );
      }

      if (f?.field_type === "enum") {
        const opts: string[] = Array.isArray(f.options) ? f.options : [];
        if (opts.length === 0) {
          push(
            "error",
            1,
            `games[${gIdx}].input_fields[${fIdx}].options`,
            fLoc,
            "枚举字段必须至少填写 1 个可选值",
            { gameIdx: gIdx },
          );
        } else if (new Set(opts).size !== opts.length) {
          push(
            "error",
            1,
            `games[${gIdx}].input_fields[${fIdx}].options`,
            fLoc,
            "枚举字段的选项不能重复",
            { gameIdx: gIdx },
          );
        }
      } else if (NUMERIC_FIELD_TYPES.has(f?.field_type)) {
        if (
          isFiniteNum(f?.min_value) &&
          isFiniteNum(f?.max_value) &&
          f.min_value > f.max_value
        ) {
          push(
            "error",
            1,
            `games[${gIdx}].input_fields[${fIdx}].bounds`,
            fLoc,
            `最小值（${f.min_value}）不能大于最大值（${f.max_value}）`,
            { gameIdx: gIdx },
          );
        }
      }
    });

    const components: any[] = Array.isArray(game?.scoring?.components)
      ? game.scoring.components
      : [];
    if (components.length === 0) {
      push("error", 1, `games[${gIdx}].scoring.components`, gLoc, "至少需要配置 1 个计分项", {
        gameIdx: gIdx,
      });
    }

    const rawFormulaVars = new Set<string>();
    for (const [fk, field] of fieldsByKey.entries()) {
      if (FORMULA_RAW_FIELD_TYPES.has(field?.field_type)) {
        rawFormulaVars.add(fk);
      }
    }

    const compKeyCount = new Map<string, number>();
    for (const c of components) {
      const ck = trimStr(c?.key);
      if (ck) compKeyCount.set(ck, (compKeyCount.get(ck) || 0) + 1);
    }
    const seenComponentKeys = new Set<string>();

    components.forEach((comp, cIdx) => {
      const cKey = typeof comp?.key === "string" ? comp.key : "";
      const cLoc = `${gLoc} · 计分项 #${cIdx + 1}「${trimStr(comp?.label) || cKey || "未命名"}」`;

      if (!cKey.trim()) {
        push("error", 1, `games[${gIdx}].scoring.components[${cIdx}].key`, cLoc, "计分项键名不能为空", {
          gameIdx: gIdx,
        });
      } else if (!KEY_RE.test(cKey)) {
        push(
          "error",
          1,
          `games[${gIdx}].scoring.components[${cIdx}].key`,
          cLoc,
          `计分项键名「${cKey}」格式非法：必须以小写英文字母开头，仅含小写字母、数字和下划线`,
          { gameIdx: gIdx },
        );
      } else if ((compKeyCount.get(cKey) || 0) > 1) {
        push(
          "error",
          1,
          `games[${gIdx}].scoring.components[${cIdx}].key`,
          cLoc,
          `计分项键名「${cKey}」重复`,
          { gameIdx: gIdx },
        );
      }

      if (!trimStr(comp?.label)) {
        push(
          "error",
          1,
          `games[${gIdx}].scoring.components[${cIdx}].label`,
          cLoc,
          "计分项中文名称不能为空",
          { gameIdx: gIdx },
        );
      }

      const kind = comp?.kind;
      if (kind !== "formula") {
        const srcKey = trimStr(comp?.source_field);
        const srcField = srcKey ? fieldsByKey.get(srcKey) : undefined;
        if (!srcKey) {
          push(
            "error",
            1,
            `games[${gIdx}].scoring.components[${cIdx}].source_field`,
            cLoc,
            "请选择来源录入字段",
            { gameIdx: gIdx },
          );
        } else if (!srcField) {
          push(
            "error",
            1,
            `games[${gIdx}].scoring.components[${cIdx}].source_field`,
            cLoc,
            `来源字段「${srcKey}」在上方录入字段中不存在`,
            { gameIdx: gIdx },
          );
        } else if (
          (kind === "range_table" || kind === "linear") &&
          !NUMERIC_FIELD_TYPES.has(srcField.field_type)
        ) {
          push(
            "error",
            1,
            `games[${gIdx}].scoring.components[${cIdx}].source_field`,
            cLoc,
            `「${kind === "range_table" ? "分段区间" : "线性换算"}」的来源字段必须是小数或整数类型，当前「${srcKey}」为 ${srcField.field_type}`,
            { gameIdx: gIdx },
          );
        }

        if (kind === "lookup") {
          const mapping = comp?.mapping && typeof comp.mapping === "object" ? comp.mapping : {};
          const mappingKeys = Object.keys(mapping);
          if (mappingKeys.length === 0) {
            push(
              "error",
              1,
              `games[${gIdx}].scoring.components[${cIdx}].mapping`,
              cLoc,
              "查表映射至少需要配置 1 组「选项 → 得分」",
              { gameIdx: gIdx },
            );
          } else if (srcField?.field_type === "enum" && Array.isArray(srcField.options)) {
            const optSet = new Set<string>(srcField.options);
            const mapSet = new Set<string>(mappingKeys);
            const extra = mappingKeys.filter((k) => !optSet.has(k));
            const missing = srcField.options.filter((o: string) => !mapSet.has(o));
            if (extra.length > 0) {
              push(
                "warning",
                1,
                `games[${gIdx}].scoring.components[${cIdx}].mapping`,
                cLoc,
                `查表中的选项「${extra.join("、")}」未在录入字段允许值中声明，直接输入会被校验拦截`,
                { gameIdx: gIdx },
              );
            }
            if (missing.length > 0 && comp?.default == null) {
              push(
                "warning",
                1,
                `games[${gIdx}].scoring.components[${cIdx}].mapping`,
                cLoc,
                `录入选项「${missing.join("、")}」尚未配置查表得分，录分时可能因未命中报错`,
                { gameIdx: gIdx },
              );
            }
          }
        } else if (kind === "range_table") {
          const rules: any[] = Array.isArray(comp?.rules) ? comp.rules : [];
          if (rules.length === 0) {
            push(
              "error",
              1,
              `games[${gIdx}].scoring.components[${cIdx}].rules`,
              cLoc,
              "分段区间至少需要配置 1 个分档规则",
              { gameIdx: gIdx },
            );
          }
          rules.forEach((r, rIdx) => {
            if (isFiniteNum(r?.min) && isFiniteNum(r?.max) && r.min > r.max) {
              push(
                "error",
                1,
                `games[${gIdx}].scoring.components[${cIdx}].rules[${rIdx}]`,
                `${cLoc} · 档位 #${rIdx + 1}`,
                `区间下界（${r.min}）不能大于上界（${r.max}）`,
                { gameIdx: gIdx },
              );
            }
          });
        } else if (kind === "linear") {
          if (
            isFiniteNum(comp?.clamp_min) &&
            isFiniteNum(comp?.clamp_max) &&
            comp.clamp_min > comp.clamp_max
          ) {
            push(
              "error",
              1,
              `games[${gIdx}].scoring.components[${cIdx}].clamp`,
              cLoc,
              `下限截断（${comp.clamp_min}）不能大于上限截断（${comp.clamp_max}）`,
              { gameIdx: gIdx },
            );
          }
          if (comp?.precision != null && (!Number.isInteger(comp.precision) || comp.precision < 0)) {
            push(
              "error",
              1,
              `games[${gIdx}].scoring.components[${cIdx}].precision`,
              cLoc,
              "保留小数位必须是非负整数",
              { gameIdx: gIdx },
            );
          }
        }
      } else {
        const expr = trimStr(comp?.expression);
        if (!expr) {
          push(
            "error",
            1,
            `games[${gIdx}].scoring.components[${cIdx}].expression`,
            cLoc,
            "自定义公式表达式不能为空",
            { gameIdx: gIdx },
          );
        } else {
          const formulaErr = checkFormulaExpression(
            expr,
            new Set([...rawFormulaVars, ...seenComponentKeys]),
          );
          if (formulaErr) {
            push(
              "error",
              1,
              `games[${gIdx}].scoring.components[${cIdx}].expression`,
              cLoc,
              formulaErr,
              { gameIdx: gIdx },
            );
          }
        }
      }
      if (cKey.trim()) seenComponentKeys.add(cKey.trim());
    });

    const totalFormulaVars = new Set([...rawFormulaVars, ...seenComponentKeys]);
    const totalFormula = trimStr(game?.scoring?.total_formula);
    if (totalFormula) {
      const totalErr = checkFormulaExpression(totalFormula, totalFormulaVars);
      if (totalErr) {
        push(
          "error",
          1,
          `games[${gIdx}].scoring.total_formula`,
          `${gLoc} · 单曲总分公式`,
          totalErr,
          { gameIdx: gIdx },
        );
      }
    }

    const tieMetrics =
      game?.scoring?.tie_metrics && typeof game.scoring.tie_metrics === "object"
        ? game.scoring.tie_metrics
        : {};
    for (const [metricKey, expr] of Object.entries(tieMetrics)) {
      const trimmedExpr = trimStr(expr);
      if (!trimmedExpr) {
        push(
          "error",
          1,
          `games[${gIdx}].scoring.tie_metrics.${metricKey}`,
          `${gLoc} · 破平指标「${metricKey}」`,
          "破平指标表达式不能为空",
          { gameIdx: gIdx },
        );
      } else {
        const tieErr = checkFormulaExpression(trimmedExpr, totalFormulaVars);
        if (tieErr) {
          push(
            "error",
            1,
            `games[${gIdx}].scoring.tie_metrics.${metricKey}`,
            `${gLoc} · 破平指标「${metricKey}」`,
            tieErr,
            { gameIdx: gIdx },
          );
        }
      }
    }
  });

  // ── Step 2: Tracks, Stages & Task Pools ───────────────────────
  if (tracks.length === 0) {
    push("error", 2, "tracks", "步骤 3 · 赛道分组", "至少需要配置 1 个赛道");
  }

  const trackIdCount = new Map<string, number>();
  for (const t of tracks) {
    const tid = trimStr(t?.track_id);
    if (tid) trackIdCount.set(tid, (trackIdCount.get(tid) || 0) + 1);
  }
  const tracksById = new Map<string, any>();

  tracks.forEach((track, tIdx) => {
    const tid = trimStr(track?.track_id);
    const tLoc = `步骤 3 · 赛道 #${tIdx + 1}「${trimStr(track?.name) || tid || "未命名"}」`;
    if (!tid) {
      push("error", 2, `tracks[${tIdx}].track_id`, tLoc, "赛道 ID 不能为空");
    } else if ((trackIdCount.get(tid) || 0) > 1) {
      push("error", 2, `tracks[${tIdx}].track_id`, tLoc, `赛道 ID「${tid}」重复`);
    } else {
      tracksById.set(tid, track);
    }
    if (!trimStr(track?.name)) {
      push("error", 2, `tracks[${tIdx}].name`, tLoc, "赛道名称不能为空");
    }
    if (Array.isArray(track?.allowed_game_ids)) {
      const unknownGames = track.allowed_game_ids.filter((gid: string) => !validGameIds.has(gid));
      if (unknownGames.length > 0) {
        push(
          "error",
          2,
          `tracks[${tIdx}].allowed_game_ids`,
          tLoc,
          `限定游戏引用了不存在的游戏 ID：${unknownGames.join("、")}`,
        );
      }
    }
  });

  if (stages.length === 0) {
    push("error", 2, "stages", "步骤 3 · 赛程阶段", "至少需要配置 1 个赛程阶段");
  }

  const stageIdCount = new Map<string, number>();
  for (const s of stages) {
    const sid = trimStr(s?.stage_id);
    if (sid) stageIdCount.set(sid, (stageIdCount.get(sid) || 0) + 1);
  }
  const validStageIds = new Set(stageIdCount.keys());

  stages.forEach((stage, sIdx) => {
    const sid = trimStr(stage?.stage_id);
    const sLabel = trimStr(stage?.name) || sid || `阶段 #${sIdx + 1}`;
    const sLoc = `步骤 3 · 阶段「${sLabel}」`;

    if (!sid) {
      push("error", 2, `stages[${sIdx}].stage_id`, sLoc, "阶段 ID 不能为空", { stageIdx: sIdx });
    } else if ((stageIdCount.get(sid) || 0) > 1) {
      push("error", 2, `stages[${sIdx}].stage_id`, sLoc, `阶段 ID「${sid}」重复`, {
        stageIdx: sIdx,
      });
    }
    if (!trimStr(stage?.name)) {
      push("error", 2, `stages[${sIdx}].name`, sLoc, "阶段名称不能为空", { stageIdx: sIdx });
    }

    if (stage?.start_time && stage?.end_time) {
      const startMs = Date.parse(stage.start_time);
      const endMs = Date.parse(stage.end_time);
      if (Number.isFinite(startMs) && Number.isFinite(endMs) && startMs >= endMs) {
        push("error", 2, `stages[${sIdx}].time_window`, sLoc, "开始时间必须早于结束时间", {
          stageIdx: sIdx,
        });
      }
    }

    const sel = stage?.game_selection || {};
    const minG = sel.min_games ?? 1;
    const maxG = sel.max_games ?? 1;
    if (!Number.isInteger(minG) || minG < 1) {
      push("error", 2, `stages[${sIdx}].game_selection.min_games`, sLoc, "最少选游数必须是 ≥ 1 的整数", {
        stageIdx: sIdx,
      });
    }
    if (!Number.isInteger(maxG) || maxG < 1) {
      push("error", 2, `stages[${sIdx}].game_selection.max_games`, sLoc, "最多选游数必须是 ≥ 1 的整数", {
        stageIdx: sIdx,
      });
    } else if (Number.isInteger(minG) && minG > maxG) {
      push(
        "error",
        2,
        `stages[${sIdx}].game_selection.max_games`,
        sLoc,
        `最少选游数（${minG}）不能大于最多选游数（${maxG}）`,
        { stageIdx: sIdx },
      );
    } else if (games.length > 0 && maxG > games.length) {
      push(
        "warning",
        2,
        `stages[${sIdx}].game_selection.max_games`,
        sLoc,
        `最多选游数（${maxG}）超过了当前已配置的游戏总数（${games.length}）`,
        { stageIdx: sIdx },
      );
    }

    const policy = stage?.submission_policy || {};
    if (policy.quota_mode && policy.quota_mode !== "unlimited") {
      if (policy.max_count == null || !Number.isInteger(policy.max_count) || policy.max_count < 0) {
        push(
          "error",
          2,
          `stages[${sIdx}].submission_policy.max_count`,
          sLoc,
          "启用配额限制时，最大允许次数必须是 ≥ 0 的整数",
          { stageIdx: sIdx },
        );
      }
    }

    if (
      stage?.task_aggregation?.mode === "top_n" &&
      (!Number.isInteger(stage.task_aggregation.top_n) || stage.task_aggregation.top_n < 1)
    ) {
      push(
        "error",
        2,
        `stages[${sIdx}].task_aggregation.top_n`,
        sLoc,
        "单游戏 Top-N 汇总的 N 必须是 ≥ 1 的整数",
        { stageIdx: sIdx },
      );
    }
    if (
      stage?.game_aggregation?.mode === "top_n" &&
      (!Number.isInteger(stage.game_aggregation.top_n) || stage.game_aggregation.top_n < 1)
    ) {
      push(
        "error",
        2,
        `stages[${sIdx}].game_aggregation.top_n`,
        sLoc,
        "跨游戏 Top-N 汇总的 N 必须是 ≥ 1 的整数",
        { stageIdx: sIdx },
      );
    }

    const syncPolicies =
      stage?.sync_policies && typeof stage.sync_policies === "object" ? stage.sync_policies : {};
    for (const [spGid, sp] of Object.entries<any>(syncPolicies)) {
      if (!validGameIds.has(spGid)) {
        push(
          "error",
          2,
          `stages[${sIdx}].sync_policies.${spGid}`,
          `${sLoc} · 自动拉分`,
          `同步策略引用了不存在的游戏 ID「${spGid}」`,
          { stageIdx: sIdx },
        );
      }
      if (sp?.auto_sync_enabled && !trimStr(sp?.provider_id)) {
        push(
          "error",
          2,
          `stages[${sIdx}].sync_policies.${spGid}.provider_id`,
          `${sLoc} · 自动拉分（${spGid}）`,
          "启用自动同步时必须选择拉分数据源",
          { stageIdx: sIdx },
        );
      }
      if (
        sp?.schedule_kind === "interval" &&
        (!Number.isInteger(sp?.interval_minutes) || sp.interval_minutes < 5)
      ) {
        push(
          "error",
          2,
          `stages[${sIdx}].sync_policies.${spGid}.interval_minutes`,
          `${sLoc} · 自动拉分（${spGid}）`,
          "定时间隔必须 ≥ 5 分钟",
          { stageIdx: sIdx },
        );
      }
      if (sp?.schedule_kind === "cron" && !trimStr(sp?.cron_expr)) {
        push(
          "error",
          2,
          `stages[${sIdx}].sync_policies.${spGid}.cron_expr`,
          `${sLoc} · 自动拉分（${spGid}）`,
          "Cron 调度表达式不能为空",
          { stageIdx: sIdx },
        );
      }
    }

    const trackPools =
      stage?.track_pools && typeof stage.track_pools === "object" ? stage.track_pools : {};
    let totalTasksInStage = 0;
    for (const [poolTrack, gamePools] of Object.entries<any>(trackPools)) {
      const trackObj = tracksById.get(poolTrack);
      if (!trackObj) {
        push(
          "error",
          2,
          `stages[${sIdx}].track_pools.${poolTrack}`,
          `${sLoc} · 课题曲库`,
          `曲库引用了不存在的赛道 ID「${poolTrack}」`,
          { stageIdx: sIdx },
        );
        continue;
      }
      if (!gamePools || typeof gamePools !== "object") continue;
      const allowedSet = Array.isArray(trackObj.allowed_game_ids)
        ? new Set<string>(trackObj.allowed_game_ids)
        : null;

      for (const [poolGame, tasksRaw] of Object.entries<any>(gamePools)) {
        const tasks: any[] = Array.isArray(tasksRaw) ? tasksRaw : [];
        const poolLoc = `${sLoc} · 曲库「${trackObj.name || poolTrack} / ${poolGame}」`;
        if (!validGameIds.has(poolGame)) {
          push(
            "error",
            2,
            `stages[${sIdx}].track_pools.${poolTrack}.${poolGame}`,
            poolLoc,
            `曲库引用了不存在的游戏 ID「${poolGame}」`,
            { stageIdx: sIdx, trackId: poolTrack },
          );
          continue;
        }
        if (allowedSet && !allowedSet.has(poolGame)) {
          push(
            "error",
            2,
            `stages[${sIdx}].track_pools.${poolTrack}.${poolGame}`,
            poolLoc,
            `赛道「${trackObj.name || poolTrack}」未允许使用游戏「${poolGame}」`,
            { stageIdx: sIdx, trackId: poolTrack, poolGameId: poolGame },
          );
        }

        totalTasksInStage += tasks.length;
        const taskIdCount = new Map<string, number>();
        for (const t of tasks) {
          const tid = trimStr(t?.task_id);
          if (tid) taskIdCount.set(tid, (taskIdCount.get(tid) || 0) + 1);
        }
        tasks.forEach((task, idx) => {
          const tid = trimStr(task?.task_id);
          const taskLoc = `${poolLoc} · 课题曲 #${idx + 1}`;
          if (!tid) {
            push(
              "error",
              2,
              `stages[${sIdx}].track_pools.${poolTrack}.${poolGame}[${idx}].task_id`,
              taskLoc,
              "课题 ID 不能为空",
              { stageIdx: sIdx, trackId: poolTrack, poolGameId: poolGame },
            );
          } else if ((taskIdCount.get(tid) || 0) > 1) {
            push(
              "error",
              2,
              `stages[${sIdx}].track_pools.${poolTrack}.${poolGame}[${idx}].task_id`,
              taskLoc,
              `课题 ID「${tid}」在同一赛道/游戏曲库内重复`,
              { stageIdx: sIdx, trackId: poolTrack, poolGameId: poolGame },
            );
          }
          if (!isValidJacketUrl(task?.jacket_url)) {
            push(
              "error",
              2,
              `stages[${sIdx}].track_pools.${poolTrack}.${poolGame}[${idx}].jacket_url`,
              taskLoc,
              "曲绘 URL 仅允许 http://、https:// 或单斜杠开头的相对路径",
              { stageIdx: sIdx, trackId: poolTrack, poolGameId: poolGame },
            );
          }
        });
      }
    }

    if (totalTasksInStage === 0) {
      push(
        "warning",
        2,
        `stages[${sIdx}].track_pools`,
        `${sLoc} · 课题曲库`,
        "该阶段尚未配置任何课题曲（选手选游后将无可录入的曲目）",
        { stageIdx: sIdx },
      );
    }
  });

  // ── Step 3: Leaderboards ──────────────────────────────────────
  const boardIdCount = new Map<string, number>();
  for (const b of leaderboards) {
    const bid = trimStr(b?.leaderboard_id);
    if (bid) boardIdCount.set(bid, (boardIdCount.get(bid) || 0) + 1);
  }

  leaderboards.forEach((board, bIdx) => {
    const bid = trimStr(board?.leaderboard_id);
    const bLoc = `步骤 4 · 榜单 #${bIdx + 1}「${trimStr(board?.title) || bid || "未命名"}」`;

    if (!bid) {
      push("error", 3, `leaderboards[${bIdx}].leaderboard_id`, bLoc, "榜单 ID 不能为空");
    } else if ((boardIdCount.get(bid) || 0) > 1) {
      push("error", 3, `leaderboards[${bIdx}].leaderboard_id`, bLoc, `榜单 ID「${bid}」重复`);
    }
    if (!trimStr(board?.title)) {
      push("error", 3, `leaderboards[${bIdx}].title`, bLoc, "榜单标题不能为空");
    }

    const stageIds: string[] = Array.isArray(board?.stage_ids) ? board.stage_ids : [];
    if (stageIds.length === 0) {
      push("error", 3, `leaderboards[${bIdx}].stage_ids`, bLoc, "至少需要选择 1 个统计阶段");
    } else {
      const unknownStages = stageIds.filter((id) => !validStageIds.has(id));
      if (unknownStages.length > 0) {
        push(
          "error",
          3,
          `leaderboards[${bIdx}].stage_ids`,
          bLoc,
          `引用了不存在的阶段 ID：${unknownStages.join("、")}`,
        );
      }
    }

    if (board?.track_id && !tracksById.has(board.track_id)) {
      push(
        "error",
        3,
        `leaderboards[${bIdx}].track_id`,
        bLoc,
        `限定赛道引用了不存在的赛道 ID「${board.track_id}」`,
      );
    }

    if (board?.cutoff && (!Number.isInteger(board.cutoff.rank) || board.cutoff.rank < 1)) {
      push("error", 3, `leaderboards[${bIdx}].cutoff.rank`, bLoc, "晋级线名次必须是 ≥ 1 的整数");
    }

    if (board?.subject === "team" && board?.team_aggregation) {
      const agg = board.team_aggregation;
      if (agg.mode === "top_k_members" && (!Number.isInteger(agg.top_k) || agg.top_k < 1)) {
        push("error", 3, `leaderboards[${bIdx}].team_aggregation.top_k`, bLoc, "取前 K 名必须是 ≥ 1 的整数");
      }
      if (agg.mode === "formula") {
        const teamExpr = trimStr(agg.formula);
        if (!teamExpr) {
          push("error", 3, `leaderboards[${bIdx}].team_aggregation.formula`, bLoc, "团队汇总公式不能为空");
        } else {
          const teamFormulaErr = checkFormulaExpression(teamExpr, TEAM_FORMULA_ALLOWED_VARS);
          if (teamFormulaErr) {
            push("error", 3, `leaderboards[${bIdx}].team_aggregation.formula`, bLoc, teamFormulaErr);
          }
        }
      }
    }

    const sortKeys: any[] = Array.isArray(board?.sort_keys) ? board.sort_keys : [];
    if (sortKeys.length === 0) {
      push("error", 3, `leaderboards[${bIdx}].sort_keys`, bLoc, "至少需要配置 1 个排序键");
    }
  });

  return issues;
}

export function validateScorePayload(
  fields: any[],
  payload: Record<string, any>,
): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const field of fields || []) {
    const key = field?.key;
    if (!key) continue;
    const label = field.label || key;
    const val = payload[key];
    const empty = val === undefined || val === null || val === "";
    if (empty) {
      if (field.required !== false && field.field_type !== "boolean") {
        errors[key] = `请填写${label}`;
      }
      continue;
    }
    if (field.field_type === "enum") {
      const opts: string[] = Array.isArray(field.options) ? field.options : [];
      if (opts.length > 0 && !opts.includes(String(val))) {
        errors[key] = `必须是 ${opts.join(" / ")} 之一`;
      }
      continue;
    }
    if (field.field_type === "integer") {
      const num = typeof val === "number" ? val : Number(val);
      if (!Number.isFinite(num) || !Number.isInteger(num)) {
        errors[key] = "必须是整数";
        continue;
      }
      if (isFiniteNum(field.min_value) && num < field.min_value) {
        errors[key] = `不能小于 ${field.min_value}`;
      } else if (isFiniteNum(field.max_value) && num > field.max_value) {
        errors[key] = `不能大于 ${field.max_value}`;
      }
      continue;
    }
    if (field.field_type === "number") {
      const num = typeof val === "number" ? val : Number(val);
      if (!Number.isFinite(num)) {
        errors[key] = "必须是有效数值";
        continue;
      }
      if (isFiniteNum(field.min_value) && num < field.min_value) {
        errors[key] = `不能小于 ${field.min_value}`;
      } else if (isFiniteNum(field.max_value) && num > field.max_value) {
        errors[key] = `不能大于 ${field.max_value}`;
      }
    }
  }
  return errors;
}
