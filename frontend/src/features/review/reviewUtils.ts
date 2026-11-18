export const RESUME_DIMENSION_LABELS: Record<string, string> = {
  technical_depth: "技术深度",
  project_articulation: "项目表达",
  communication: "表达能力",
  problem_solving: "问题解决",
};

export const JOB_PREP_DIMENSION_LABELS: Record<string, string> = {
  role_fit: "岗位匹配",
  technical_depth: "技术深度",
  project_relevance: "项目相关性",
  engineering_quality: "工程质量",
  communication: "表达能力",
};

export function getScoreLevel(score: number): { label: string; color: string } {
  if (score >= 9) return { label: "卓越", color: "var(--green)" };
  if (score >= 8) return { label: "优秀", color: "var(--green)" };
  if (score >= 6) return { label: "良好", color: "var(--primary)" };
  if (score >= 4) return { label: "待提升", color: "var(--warning)" };
  return { label: "需重练", color: "var(--red)" };
}
