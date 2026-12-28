import type { Join } from "./types.ts";

export interface Stop {
  layer: number;
  row: number;
}

export interface Layout {
  layers: number;
  rows: number;
  at: Map<string, Stop>;
  edges: { join: Join; via: Stop[] }[]; // the layers an edge crosses on its way, so that it runs past the tables there
}

/** Tables with facts on the left, the tables they look things up in on the right. */
export function layout(tables: string[], joins: Join[]): Layout {
  const to = new Map(tables.map((name) => [name, joins.filter((join) => join.left === name).map((join) => join.right)]));
  const depth = new Map<string, number>();
  const measure = (name: string, path: string[] = []): number => {
    if (path.includes(name)) return 0;
    const known = depth.get(name);
    if (known !== undefined) return known;
    const found = Math.max(0, ...(to.get(name) ?? []).map((next) => measure(next, [...path, name]) + 1));
    depth.set(name, found);
    return found;
  };
  const deepest = Math.max(0, ...tables.map((name) => measure(name)));
  const layerOf = (name: string) => deepest - (depth.get(name) ?? 0);

  // an edge that skips a layer gets a place of its own in it
  const layers: string[][] = Array.from({ length: deepest + 1 }, () => []);
  for (const name of tables) layers[layerOf(name)]!.push(name);
  const chains = joins
    .filter((join) => to.has(join.left) && to.has(join.right))
    .map((join, index) => {
      const [first, last] = [layerOf(join.left), layerOf(join.right)];
      const between = Array.from({ length: Math.max(0, last - first - 1) }, (_, step) => ({ id: `${index}/${step}`, layer: first + 1 + step }));
      for (const place of between) layers[place.layer]!.push(place.id);
      return { join, ids: [join.left, ...between.map((place) => place.id), join.right] };
    });

  // everything moves next to what it is joined with, a few rounds are enough for a warehouse of this size
  const neighbours = new Map<string, string[]>();
  for (const { ids } of chains)
    ids.forEach((id, step) => neighbours.set(id, [...(neighbours.get(id) ?? []), ...ids.slice(Math.max(0, step - 1), step), ...ids.slice(step + 1, step + 2)]));
  const place = new Map<string, number>();
  const settle = (items: string[]) => items.forEach((id, row) => place.set(id, row + (rows - items.length) / 2));
  const rows = Math.max(...layers.map((items) => items.length));
  layers.forEach(settle);
  for (let round = 0; round < 8; round++)
    for (const items of round % 2 ? layers : [...layers].reverse()) {
      const pull = new Map(
        items.map((id) => {
          const near = (neighbours.get(id) ?? []).map((other) => place.get(other)!);
          return [id, near.length ? near.reduce((sum, row) => sum + row, 0) / near.length : place.get(id)!];
        }),
      );
      items.sort((a, b) => pull.get(a)! - pull.get(b)!);
      settle(items);
    }

  const stop = (id: string): Stop => ({ layer: layers.findIndex((items) => items.includes(id)), row: place.get(id)! });
  return {
    layers: layers.length,
    rows,
    at: new Map(tables.map((name) => [name, stop(name)])),
    edges: chains.map(({ join, ids }) => ({ join, via: ids.map(stop) })),
  };
}
