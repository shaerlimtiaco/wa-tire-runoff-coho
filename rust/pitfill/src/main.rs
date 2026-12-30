//! Command line: pitfill IN.bin OUT.bin ROWS COLS [EPSILON]
//! IN and OUT are raw little-endian float64 grids in row-major order (NaN = no data),
//! which is what numpy's `array.astype("<f8").tofile(path)` writes.

use std::env;
use std::fs;
use std::process::exit;
use std::time::Instant;

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 5 {
        eprintln!("usage: pitfill IN.bin OUT.bin ROWS COLS [EPSILON]");
        exit(2);
    }
    let rows: usize = args[3].parse().expect("ROWS must be a whole number");
    let cols: usize = args[4].parse().expect("COLS must be a whole number");
    let epsilon: f64 = args
        .get(5)
        .map_or(1e-4, |e| e.parse().expect("EPSILON must be a number"));

    let bytes = fs::read(&args[1]).expect("could not read the input grid");
    if bytes.len() != rows * cols * 8 {
        eprintln!(
            "input has {} bytes, expected {} for {rows} x {cols} float64 cells",
            bytes.len(),
            rows * cols * 8
        );
        exit(1);
    }
    let dem: Vec<f64> = bytes
        .chunks_exact(8)
        .map(|b| f64::from_le_bytes(b.try_into().unwrap()))
        .collect();

    let start = Instant::now();
    let filled = pitfill::priority_flood_fill(&dem, rows, cols, epsilon);
    let seconds = start.elapsed().as_secs_f64();

    let out: Vec<u8> = filled.iter().flat_map(|z| z.to_le_bytes()).collect();
    fs::write(&args[2], out).expect("could not write the output grid");
    // The fill time alone (not file reading), so the comparison with Python is fair.
    println!("{seconds:.4}");
}
