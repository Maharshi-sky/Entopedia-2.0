// Yearly average USD/INR rates from fxtop.com (historical rates, yearly averages), read 2026-11-27.
// fxtop blocks automated access, so these are copied by hand. Past years are final; the current
// year's average moves, so update it (and add the new year) from fxtop now and then.
// A deal's amount is converted with the average of the year it was announced.

export const FX_SOURCE = "fxtop.com yearly average, as of 27 Nov 2026";

export const USD_INR_YEARLY_AVERAGE: Record<number, number> = {
  2026: 94.079364, // year to date (233 working days)
  2025: 87.166098,
  2024: 83.668066,
  2023: 82.591876,
  2022: 78.627603,
  2021: 73.944862,
  2020: 74.10833,
  2019: 70.4273,
  2018: 68.448351,
  2017: 65.128967,
  2016: 67.197565,
  2015: 64.178069,
  2014: 61.02262,
  2013: 58.638576,
  2012: 53.434264,
  2011: 46.677065,
  2010: 45.722747,
};

const YEARS = Object.keys(USD_INR_YEARLY_AVERAGE).map(Number);
const FIRST = Math.min(...YEARS);
const LAST = Math.max(...YEARS);

/** The yearly average for a year; outside the table, the nearest year we have. */
export function usdInrRate(year: number): number {
  const y = Math.min(LAST, Math.max(FIRST, Math.trunc(year)));
  return USD_INR_YEARLY_AVERAGE[y];
}
