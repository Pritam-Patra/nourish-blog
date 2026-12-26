// Lets the admin panel run in Chrome older than 140, which lacks the
// built-in Uint8Array base64/hex functions. Does nothing in newer browsers.
(() => {
  const add = (target, name, value) => {
    if (typeof target[name] !== "function") {
      Object.defineProperty(target, name, { value, writable: true, configurable: true });
    }
  };
  const proto = Uint8Array.prototype;

  add(proto, "toHex", function toHex() {
    let out = "";
    for (const b of this) out += b.toString(16).padStart(2, "0");
    return out;
  });
  add(Uint8Array, "fromHex", function fromHex(text) {
    if (typeof text !== "string") throw new TypeError("expected a string");
    if (text.length % 2 || /[^0-9a-f]/i.test(text)) throw new SyntaxError("invalid hex string");
    return Uint8Array.from({ length: text.length / 2 }, (_, i) => parseInt(text.substr(i * 2, 2), 16));
  });
  add(proto, "toBase64", function toBase64({ alphabet = "base64", omitPadding = false } = {}) {
    let bin = "";
    for (let i = 0; i < this.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, this.subarray(i, i + 0x8000));
    }
    let out = btoa(bin);
    if (alphabet === "base64url") out = out.replaceAll("+", "-").replaceAll("/", "_");
    return omitPadding ? out.replace(/=+$/, "") : out;
  });
  add(Uint8Array, "fromBase64", function fromBase64(text, { alphabet = "base64" } = {}) {
    if (typeof text !== "string") throw new TypeError("expected a string");
    if (alphabet === "base64url") {
      if (/[+/]/.test(text)) throw new SyntaxError("invalid base64url string");
      text = text.replaceAll("-", "+").replaceAll("_", "/");
    }
    let bin;
    try {
      bin = atob(text);
    } catch {
      throw new SyntaxError("invalid base64 string");
    }
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  });
})();
