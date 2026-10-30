export function filterModels<T extends { id: string; label: string; conn: string }>(models: T[], query: string): T[] {
  const needle = query.trim().toLowerCase();
  return needle ? models.filter((model) => [model.id, model.label, model.conn].some((value) => value.toLowerCase().includes(needle))) : models;
}
