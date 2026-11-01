import type { ComparisonDimension } from "./taskWorkspace";

// A partial set of estimates must never look like a comparable total score.
export function weightedEstimate(dimensions:ComparisonDimension[],scores:Record<string,number|null>) {
  if(!dimensions.length)return null;
  let total=0,weight=0;
  for(const item of dimensions){
    const score=scores[item.id];
    if(typeof score !== "number" || !Number.isFinite(score) || score<1 || score>5 || !Number.isFinite(item.weight) || item.weight<=0)return null;
    total+=score*item.weight;weight+=item.weight;
  }
  return total/weight;
}
