//! heic2png: turn a HEIC / HEIF photo into a PNG that an AI model can read.
//!
//! Usage: heic2png <input.heic> <output.png> [--max-size PIXELS]
//!
//! Decodes the primary image with libheif (rotation and mirroring applied, so the result is
//! upright), scales it down so its longest side is at most --max-size pixels (default 2048;
//! 0 keeps the full size), and writes an 8-bit RGB or RGBA PNG. No metadata is copied, so EXIF
//! details such as the GPS position stay out of the PNG.
//!
//! On success it prints one JSON line, e.g. {"width":2048,"height":1536,"source_width":4032,
//! "source_height":3024}. Errors go to stderr: exit code 1 for a file it cannot convert, 2 for a
//! wrong command line.

use std::path::PathBuf;
use std::process::ExitCode;

use image::imageops::FilterType;
use image::{DynamicImage, ImageBuffer, ImageFormat};
use libheif_rs::{ColorSpace, HeifContext, LibHeif, RgbChroma};

const DEFAULT_MAX_SIZE: u32 = 2048;
const USAGE: &str = "usage: heic2png <input.heic> <output.png> [--max-size PIXELS]";

#[derive(Debug, PartialEq)]
struct Args {
    input: PathBuf,
    output: PathBuf,
    max_size: u32,
}

fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut paths = Vec::new();
    let mut max_size = DEFAULT_MAX_SIZE;
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        if arg == "--max-size" {
            let value = rest.next().ok_or("--max-size needs a number of pixels")?;
            max_size = value.parse().map_err(|_| format!("--max-size: not a number of pixels: {value}"))?;
        } else if let Some(value) = arg.strip_prefix("--max-size=") {
            max_size = value.parse().map_err(|_| format!("--max-size: not a number of pixels: {value}"))?;
        } else if arg.starts_with("--") {
            return Err(format!("unknown option {arg}"));
        } else {
            paths.push(PathBuf::from(arg));
        }
    }
    match <[PathBuf; 2]>::try_from(paths) {
        Ok([input, output]) => Ok(Args { input, output, max_size }),
        Err(_) => Err("expected an input and an output path".into()),
    }
}

/// The size after scaling the longest side down to `max_size` (never up), keeping the aspect ratio.
fn fit(width: u32, height: u32, max_size: u32) -> (u32, u32) {
    let longest = width.max(height);
    if max_size == 0 || longest <= max_size {
        return (width, height);
    }
    let scale = |side: u32| ((u64::from(side) * u64::from(max_size) + u64::from(longest) / 2) / u64::from(longest)).max(1) as u32;
    (scale(width), scale(height))
}

fn convert(args: &Args) -> Result<String, String> {
    let input = args.input.to_str().ok_or("the input path is not valid UTF-8")?;
    let context = HeifContext::read_from_file(input).map_err(|e| format!("cannot read {input}: {e}"))?;
    let handle = context.primary_image_handle().map_err(|e| format!("no image in {input}: {e}"))?;
    let alpha = handle.has_alpha_channel();
    let chroma = if alpha { RgbChroma::Rgba } else { RgbChroma::Rgb };
    let decoded = LibHeif::new()
        .decode(&handle, ColorSpace::Rgb(chroma), None)
        .map_err(|e| format!("cannot decode {input}: {e}"))?;

    let planes = decoded.planes();
    let plane = planes.interleaved.ok_or("libheif returned no interleaved RGB plane")?;
    let (width, height) = (plane.width, plane.height);
    let row = width as usize * if alpha { 4 } else { 3 };
    let mut pixels = Vec::with_capacity(row * height as usize);
    for line in plane.data.chunks(plane.stride).take(height as usize) {
        pixels.extend_from_slice(line.get(..row).ok_or("libheif returned a short row")?);
    }
    let image = if alpha {
        DynamicImage::ImageRgba8(ImageBuffer::from_raw(width, height, pixels).ok_or("pixel buffer has the wrong size")?)
    } else {
        DynamicImage::ImageRgb8(ImageBuffer::from_raw(width, height, pixels).ok_or("pixel buffer has the wrong size")?)
    };

    let (w, h) = fit(width, height, args.max_size);
    let image = if (w, h) == (width, height) { image } else { image.resize_exact(w, h, FilterType::Lanczos3) };
    image
        .save_with_format(&args.output, ImageFormat::Png)
        .map_err(|e| format!("cannot write {}: {e}", args.output.display()))?;
    Ok(format!(r#"{{"width":{w},"height":{h},"source_width":{width},"source_height":{height}}}"#))
}

fn main() -> ExitCode {
    let raw: Vec<String> = std::env::args().skip(1).collect();
    let args = match parse_args(&raw) {
        Ok(args) => args,
        Err(message) => {
            eprintln!("heic2png: {message}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match convert(&args) {
        Ok(summary) => {
            println!("{summary}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            eprintln!("heic2png: {message}");
            ExitCode::from(1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn strings(args: &[&str]) -> Vec<String> {
        args.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn parses_paths_and_max_size() {
        let args = parse_args(&strings(&["in.heic", "out.png", "--max-size", "1024"])).unwrap();
        assert_eq!(args, Args { input: "in.heic".into(), output: "out.png".into(), max_size: 1024 });
        assert_eq!(parse_args(&strings(&["--max-size=0", "a", "b"])).unwrap().max_size, 0);
        assert_eq!(parse_args(&strings(&["a", "b"])).unwrap().max_size, DEFAULT_MAX_SIZE);
    }

    #[test]
    fn rejects_bad_command_lines() {
        assert!(parse_args(&strings(&["only-one.heic"])).is_err());
        assert!(parse_args(&strings(&["a", "b", "c"])).is_err());
        assert!(parse_args(&strings(&["a", "b", "--max-size", "big"])).is_err());
        assert!(parse_args(&strings(&["a", "b", "--quality", "9"])).is_err());
    }

    #[test]
    fn fits_the_longest_side() {
        assert_eq!(fit(4032, 3024, 2048), (2048, 1536));
        assert_eq!(fit(3024, 4032, 2048), (1536, 2048));
        assert_eq!(fit(800, 600, 2048), (800, 600)); // never scaled up
        assert_eq!(fit(4032, 3024, 0), (4032, 3024)); // 0 keeps the size
        assert_eq!(fit(10000, 1, 100), (100, 1)); // a side never reaches 0
    }
}
