//! Priority-flood pit filling with epsilon (Barnes, Lehman and Mulla 2014).
//!
//! A line-by-line port of `priority_flood_fill` in `terrain.py`. It visits cells in exactly the
//! same order (same neighbour order, same tie-breaking counter), so it gives bit-for-bit the same
//! answer as the Python version, just faster.

use std::cmp::Ordering;
use std::collections::BinaryHeap;

/// Same order as NEIGHBOURS in terrain.py: N, NE, E, SE, S, SW, W, NW.
const NEIGHBOURS: [(isize, isize); 8] = [
    (-1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
    (1, 0),
    (1, -1),
    (0, -1),
    (-1, -1),
];

/// One cell waiting in the queue. Python's heapq pops the smallest (elevation, counter) first;
/// Rust's BinaryHeap pops the largest, so the comparison is reversed.
struct Cell {
    z: f64,
    counter: usize,
    index: usize,
}

impl PartialEq for Cell {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}
impl Eq for Cell {}
impl PartialOrd for Cell {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Cell {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .z
            .total_cmp(&self.z)
            .then_with(|| other.counter.cmp(&self.counter))
    }
}

/// Fill sinks in a row-major grid of `rows` x `cols` elevations. NaN means no data.
pub fn priority_flood_fill(dem: &[f64], rows: usize, cols: usize, epsilon: f64) -> Vec<f64> {
    assert_eq!(
        dem.len(),
        rows * cols,
        "grid size does not match rows x cols"
    );
    let mut filled = dem.to_vec();
    let mut closed: Vec<bool> = filled.iter().map(|z| z.is_nan()).collect();
    let nodata = closed.clone();
    let mut heap = BinaryHeap::new();
    let mut counter = 0;

    // Seeds: cells on the grid border or touching no-data, in row-major order like np.nonzero.
    for r in 0..rows {
        for c in 0..cols {
            let i = r * cols + c;
            if nodata[i] {
                continue;
            }
            let touches_edge = NEIGHBOURS.iter().any(|&(dr, dc)| {
                let (nr, nc) = (r as isize + dr, c as isize + dc);
                nr < 0
                    || nc < 0
                    || nr >= rows as isize
                    || nc >= cols as isize
                    || nodata[nr as usize * cols + nc as usize]
            });
            if touches_edge {
                closed[i] = true;
                heap.push(Cell {
                    z: filled[i],
                    counter,
                    index: i,
                });
                counter += 1;
            }
        }
    }

    while let Some(Cell { z, index, .. }) = heap.pop() {
        let (r, c) = ((index / cols) as isize, (index % cols) as isize);
        for &(dr, dc) in NEIGHBOURS.iter() {
            let (nr, nc) = (r + dr, c + dc);
            if nr < 0 || nc < 0 || nr >= rows as isize || nc >= cols as isize {
                continue;
            }
            let n = nr as usize * cols + nc as usize;
            if closed[n] {
                continue;
            }
            closed[n] = true;
            if filled[n] <= z {
                filled[n] = z + epsilon;
            }
            heap.push(Cell {
                z: filled[n],
                counter,
                index: n,
            });
            counter += 1;
        }
    }
    filled
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_pit_is_raised_just_above_its_lowest_neighbour() {
        // 3 x 3 bowl: the middle cell is a pit at 1, the rim is 5 with a low spot of 3.
        let dem = vec![5.0, 3.0, 5.0, 5.0, 1.0, 5.0, 5.0, 5.0, 5.0];
        let filled = priority_flood_fill(&dem, 3, 3, 1e-4);
        assert!(
            (filled[4] - 3.0001).abs() < 1e-9,
            "pit should fill to the spill point + epsilon"
        );
        assert_eq!(filled[1], 3.0, "edge cells never change");
    }

    #[test]
    fn a_flat_gets_a_slight_slope_toward_the_edge() {
        let dem = vec![2.0; 25];
        let filled = priority_flood_fill(&dem, 5, 5, 1e-4);
        assert!(
            filled[12] > filled[7],
            "the centre should end up above the ring around it"
        );
        assert!(filled[7] > filled[2], "and the ring above the edge");
    }

    #[test]
    fn no_data_cells_stay_no_data_and_act_as_edges() {
        let mut dem = vec![5.0; 9];
        dem[4] = f64::NAN;
        let filled = priority_flood_fill(&dem, 3, 3, 1e-4);
        assert!(filled[4].is_nan());
        assert!(filled.iter().filter(|z| !z.is_nan()).all(|&z| z == 5.0));
    }

    #[test]
    fn nothing_is_ever_lowered() {
        let dem: Vec<f64> = (0..400)
            .map(|i| ((i * 37 % 101) as f64).sin() * 10.0)
            .collect();
        let filled = priority_flood_fill(&dem, 20, 20, 1e-4);
        assert!(dem.iter().zip(&filled).all(|(a, b)| b >= a));
    }
}
