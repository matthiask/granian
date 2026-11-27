use anyhow::Result;
use futures::TryStreamExt;
use http_body_util::BodyExt;
use hyper::{
    HeaderMap, StatusCode,
    header::{ACCEPT_ENCODING, CONTENT_ENCODING, HeaderValue, SERVER as HK_SERVER, VARY},
};
use percent_encoding::percent_decode_str;
use std::{
    io,
    path::{Path, PathBuf},
};
use tokio::fs::File;
use tokio_util::io::ReaderStream;

use crate::{
    http::{HTTPRequest, HTTPResponse, HV_SERVER, response_404},
    workers::StaticFilesConfig,
};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Encoding {
    Zstd,
    Brotli,
    Gzip,
}

impl Encoding {
    pub const ALL: [Self; 3] = [Self::Zstd, Self::Brotli, Self::Gzip];

    fn token(self) -> &'static str {
        match self {
            Self::Zstd => "zstd",
            Self::Brotli => "br",
            Self::Gzip => "gzip",
        }
    }

    fn extension(self) -> &'static str {
        match self {
            Self::Zstd => "zst",
            Self::Brotli => "br",
            Self::Gzip => "gz",
        }
    }

    pub fn matches(self, coding: &str) -> bool {
        coding.eq_ignore_ascii_case(self.token()) || (self == Self::Gzip && coding.eq_ignore_ascii_case("x-gzip"))
    }
}

/// Returns the enabled encodings acceptable to the client
/// (as per RFC 9110 Section 12.5.3), ordered by descending q-value.
/// Ties are resolved using the order of the enabled encodings, as clients
/// generally don't express a preference through ordering.
fn negotiate_encodings(enabled: &[Encoding], accept_encoding: &str) -> Vec<Encoding> {
    let mut explicit: Vec<(Encoding, f32)> = Vec::with_capacity(enabled.len());
    let mut wildcard: Option<f32> = None;

    for item in accept_encoding.split(',') {
        let mut parts = item.split(';');
        let coding = parts.next().unwrap_or_default().trim();
        if coding.is_empty() {
            continue;
        }
        let mut q = 1.0;
        for param in parts {
            if let Some((key, value)) = param.split_once('=')
                && key.trim().eq_ignore_ascii_case("q")
            {
                q = match value.trim().parse::<f32>() {
                    Ok(v) if (0.0..=1.0).contains(&v) => v,
                    _ => 0.0,
                };
            }
        }
        if coding == "*" {
            wildcard = Some(q);
        } else if let Some(encoding) = enabled.iter().find(|enc| enc.matches(coding)) {
            explicit.push((*encoding, q));
        }
    }

    let mut ret: Vec<(Encoding, f32)> = enabled
        .iter()
        .filter_map(|enc| {
            explicit
                .iter()
                .find(|(e, _)| e == enc)
                .map(|(_, q)| *q)
                .or(wildcard)
                .filter(|q| *q > 0.0)
                .map(|q| (*enc, q))
        })
        .collect();
    ret.sort_by(|a, b| b.1.total_cmp(&a.1));
    ret.into_iter().map(|(enc, _)| enc).collect()
}

/// On Windows `canonicalize` returns verbatim paths (`\\?\C:\...`),
/// while mount points are regular paths.
#[inline(always)]
fn strip_verbatim_prefix(path: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        let str_path = path.display().to_string();
        if let Some(stripped) = str_path.strip_prefix(r"\\?\") {
            return PathBuf::from(stripped);
        }
    }
    path
}

/// Looks for a precompressed variant of `path` acceptable to the client.
/// Variants are canonicalized and checked against the mount point,
/// the same way the requested file is.
fn find_precompressed(
    path: &Path,
    mount_point: &str,
    enabled: &[Encoding],
    accept_encoding: Option<&HeaderValue>,
) -> Option<(String, Encoding)> {
    let accept_encoding = accept_encoding?.to_str().ok()?;
    for encoding in negotiate_encodings(enabled, accept_encoding) {
        let mut variant = path.as_os_str().to_owned();
        variant.push(".");
        variant.push(encoding.extension());
        // serve the variant by its own name (not its symlink target),
        // so the content type can be guessed from the original file name
        if let Ok(resolved) = Path::new(&variant).canonicalize()
            && strip_verbatim_prefix(resolved).starts_with(mount_point)
            && Path::new(&variant).is_file()
            && let Some(variant) = variant.to_str()
        {
            return Some((variant.to_owned(), encoding));
        }
    }
    None
}

#[inline(always)]
pub(crate) fn match_static_file(
    config: &StaticFilesConfig,
    req: &HTTPRequest,
) -> Option<Result<(String, Option<Encoding>)>> {
    let decoded_uri_path = percent_decode_str(req.uri().path()).decode_utf8_lossy();
    for (prefix, mount_point) in &config.mounts {
        if let Some(file_path) = decoded_uri_path.strip_prefix(prefix) {
            if !file_path.is_empty() && !file_path.starts_with('/') {
                continue;
            }

            #[cfg(not(windows))]
            let fpath = format!("{mount_point}{file_path}");
            #[cfg(windows)]
            let fpath = format!("{mount_point}{}", file_path.replace("/", "\\"));

            match Path::new(&fpath).canonicalize() {
                Ok(mut full_path) => {
                    if full_path.is_dir() {
                        match &config.dir_to_file {
                            Some(rewrite_file) => {
                                full_path = full_path.join(rewrite_file);
                            }
                            None => return Some(Err(anyhow::anyhow!("dir"))),
                        }
                    }

                    let full_path = strip_verbatim_prefix(full_path);

                    if full_path.starts_with(mount_point) {
                        // `is_file` also ensures the original exists after a `dir_to_file` rewrite
                        if !config.precompressed.is_empty()
                            && full_path.is_file()
                            && let Some((path, encoding)) = find_precompressed(
                                &full_path,
                                mount_point,
                                &config.precompressed,
                                req.headers().get(ACCEPT_ENCODING),
                            )
                        {
                            return Some(Ok((path, Some(encoding))));
                        }
                        return full_path.to_str().map(|path| Ok((path.to_owned(), None)));
                    }
                    return Some(Err(anyhow::anyhow!("outside mount path")));
                }
                Err(err) if err.kind() == io::ErrorKind::NotFound => {
                    return Some(Err(err.into()));
                }
                _ => {}
            }
        }
    }
    None
}

pub(crate) async fn serve_static_file(
    (path, encoding): (String, Option<Encoding>),
    expires: Option<String>,
    precompressed: bool,
) -> HTTPResponse {
    match File::open(&path).await {
        Ok(file) => {
            // guess the content type from the original file name
            let mime_path = encoding
                .and_then(|enc| path.strip_suffix(enc.extension())?.strip_suffix('.'))
                .unwrap_or(&path);
            let mime = mime_guess::from_path(mime_path).first();
            let stream = ReaderStream::with_capacity(file, 131_072);
            let stream_body = http_body_util::StreamBody::new(stream.map_ok(hyper::body::Frame::data));
            let mut headers = HeaderMap::new();
            let mut res = hyper::Response::new(BodyExt::map_err(stream_body, std::convert::Into::into).boxed());

            headers.insert(HK_SERVER, HV_SERVER);
            if let Some(expires) = expires {
                headers.insert(
                    "cache-control",
                    HeaderValue::from_str(&format!("max-age={expires}")).unwrap(),
                );
            }
            if let Some(mime) = mime
                && let Ok(hv) = HeaderValue::from_str(mime.essence_str())
            {
                headers.insert("content-type", hv);
            }
            if let Some(encoding) = encoding {
                headers.insert(CONTENT_ENCODING, HeaderValue::from_static(encoding.token()));
            }
            if precompressed {
                headers.insert(VARY, HeaderValue::from_name(ACCEPT_ENCODING));
            }

            *res.status_mut() = StatusCode::from_u16(200).unwrap();
            *res.headers_mut() = headers;
            res
        }
        Err(_) => {
            log::info!("Request static file {path} not found");
            response_404()
        }
    }
}
