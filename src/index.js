// requests the site's own files don't match (Cloudflare serves those before this worker runs): the R2 file the
// address names, or else the 404 page. Files are read-only: GET and HEAD only.

const CONTENT_TYPES = {
  otf: "font/otf",
  ttf: "font/ttf",
  woff: "font/woff",
  woff2: "font/woff2",
  css: "text/css",
  js: "text/javascript",
  svg: "image/svg+xml",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  webp: "image/webp",
  pdf: "application/pdf",
};

const ONE_DAY = 60 * 60 * 24;

export default {
  async fetch(request, env) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response(null, { status: 405, headers: { Allow: "GET, HEAD" } });
    }

    // the R2 file named by the address: /static/<key> is the file <key>, and an address at least two levels deep is
    // the file with its path (e.g. /articles/<name>.pdf is articles/<name>.pdf); a one-level address such as
    // /<name>.pdf names no R2 file, so the bucket's top-level files have only their /static/ address
    const url = new URL(request.url);
    const [, folder, ...rest] = url.pathname.split("/");
    if (folder === "static" || rest.length > 0) {
      const key = folder === "static" ? rest.join("/") : [folder, ...rest].join("/");
      // a file has two addresses, /<path> and /static/<path>: the /static/ one is canonical
      const canonical = folder === "static" ? null : new URL("/static" + url.pathname, url.origin);
      const file = await findFile(request, env.STATIC, key);
      if (file != null) return fileResponse(request, file, canonical);
    }
    return notFound(request, env);
  },
};

// The R2 file at a URL path, or null. A GET reads it only if the browser's copy is out of date (R2 checks the
// request's If-None-Match / If-Modified-Since); otherwise, and for a HEAD, it returns the file's metadata without
// its contents. Paths arrive percent-encoded, but keys are stored decoded (’ rather than %E2%80%99), so look up the
// decoded key first, then the path as it is, for keys containing a literal "%" that is not an escape.
async function findFile(request, bucket, path) {
  const read = (key) => (request.method === "HEAD" ? bucket.head(key) : bucket.get(key, { onlyIf: request.headers }));
  const key = decodeOrNull(path);
  const file = key ? await read(key) : null;
  if (file == null && path && key !== path) return read(path);
  return file;
}

function decodeOrNull(path) {
  try {
    return decodeURIComponent(path);
  } catch {
    return null;
  }
}

// R2 stores at most a content type with a file: the CMS media library records one on upload, but the fonts have
// none, and no file has a cache lifetime. So add what browsers need: a content type from the file extension where
// none is stored, a cache lifetime, and ETag / Last-Modified to revalidate against. Without them, browsers can't
// reuse <link rel="preload"> responses, and fetch fonts twice.
function fileResponse(request, file, canonical) {
  const headers = new Headers();
  file.writeHttpMetadata(headers);

  const extension = file.key.split(".").pop().toLowerCase();
  if (!headers.has("Content-Type") && Object.hasOwn(CONTENT_TYPES, extension)) {
    headers.set("Content-Type", CONTENT_TYPES[extension]);
  }
  if (!headers.has("Cache-Control")) {
    headers.set("Cache-Control", `public, max-age=${ONE_DAY}`);
  }
  headers.set("ETag", file.httpEtag);
  headers.set("Last-Modified", file.uploaded.toUTCString());
  if (canonical != null) {
    // the HTTP form of <link rel="canonical">, for files that have no <head> (Google reads it on PDFs)
    headers.set("Link", `<${canonical}>; rel="canonical"`);
  }

  if ("body" in file) {
    return new Response(file.body, { headers });
  }
  if (request.method === "HEAD") {
    // what a GET would send; a HEAD response has no body
    headers.set("Content-Length", String(file.size));
    return new Response(null, { headers });
  }
  // a GET without contents: the browser's copy is current
  return new Response(null, { status: 304, headers });
}

async function notFound(request, env) {
  // the page's own address: /404.html answers with a redirect to /404
  const page = await env.ASSETS.fetch(new URL("/404", request.url));
  return new Response(await page.text(), { status: 404, headers: { "Content-Type": "text/html" } });
}
