/** Round numbers for an axis that holds every value. A line may leave out zero, a bar never does. */
export function axis(values: number[], { zero, count = 4 }: { zero: boolean; count?: number }): number[] {
  let low = Math.min(...values);
  let high = Math.max(...values);
  if (zero || low < 0 || high - low > high * 0.25) [low, high] = [Math.min(0, low), Math.max(0, high)];
  if (low === high) high = low + 1;
  const power = 10 ** Math.floor(Math.log10((high - low) / count));
  for (const step of [1, 2, 5, 10, 20].map((one) => one * power)) {
    const first = Math.floor(low / step + 1e-9);
    const last = Math.ceil(high / step - 1e-9);
    if (last - first <= count + 1)
      return Array.from({ length: last - first + 1 }, (_, at) => Number(((first + at) * step).toPrecision(12)));
  }
  return [low, high];
}

/** Which of `count` labels fit when each needs `each` pixels. The last one always stays: it is the newest. */
export function spread(count: number, width: number, each: number): number[] {
  const step = Math.max(1, Math.ceil((count * each) / Math.max(width, 1)));
  return Array.from({ length: count }, (_, at) => at).filter((at) => (count - 1 - at) % step === 0);
}
