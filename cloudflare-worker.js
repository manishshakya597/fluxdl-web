// Cloudflare Worker Reverse Proxy for FluxDL (`fluxdl.dpdns.org` -> Hugging Face Space)
// 1. Replace `HF_SPACE_HOST` below with your Space host (e.g. "manish-fluxdl.hf.space").
// 2. Deploy Worker in Cloudflare Dashboard -> Build -> Compute (Workers & Pages).
// 3. Open Worker Settings -> Domains & Routes -> Add Custom Domain -> "fluxdl.dpdns.org".

const HF_SPACE_HOST = "manishflux-fluxdl.hf.space";

export default {
  async fetch(request) {
    if (HF_SPACE_HOST.startsWith("REPLACE_WITH_")) {
      return new Response(
        "Configure HF_SPACE_HOST inside your Cloudflare Worker first.",
        { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } }
      );
    }

    const incomingUrl = new URL(request.url);
    const targetUrl = new URL(request.url);
    targetUrl.hostname = HF_SPACE_HOST;
    targetUrl.protocol = "https:";

    const headers = new Headers(request.headers);
    headers.set("Host", HF_SPACE_HOST);
    headers.set("X-Forwarded-Host", incomingUrl.hostname);
    headers.set("X-Forwarded-Proto", "https");

    const proxiedRequest = new Request(targetUrl.toString(), {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
      redirect: "manual",
    });

    try {
      const upstream = await fetch(proxiedRequest);

      // Rewrite upstream redirects so browser stays on fluxdl.dpdns.org
      const respHeaders = new Headers(upstream.headers);
      const loc = respHeaders.get("Location");
      if (loc && loc.includes(HF_SPACE_HOST)) {
        respHeaders.set("Location", loc.replace(HF_SPACE_HOST, incomingUrl.hostname));
      }

      return new Response(upstream.body, {
        status: upstream.status,
        statusText: upstream.statusText,
        headers: respHeaders,
      });
    } catch (err) {
      return new Response("Upstream FluxDL Space unreachable: " + (err?.message || err), {
        status: 502,
        headers: { "Content-Type": "text/plain; charset=utf-8" },
      });
    }
  },
};
