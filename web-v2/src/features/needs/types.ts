// The board's answers about "Needs you", as contract 2 names them. Written by hand until the generated schema has them.

/** A number of things. `capped`: the board stopped counting, so it is at least this many. */
export interface Count {
  count: number;
  capped: boolean;
}
