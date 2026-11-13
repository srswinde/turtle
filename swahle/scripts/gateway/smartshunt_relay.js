/* Swahle BLU Gateway - Victron SmartShunt Instant Readout relay
 * Forwards the raw (still-encrypted) BLE advertisement for one Victron MAC to
 * the swahle web app's /hooks/solar webhook, which does the AES-CTR decrypt +
 * parse (swahle/modules/solar/victron.py). The gateway never sees plaintext.
 *
 * Normally one reading per minIntervalSeconds. The web app calls
 *   GET /script/<id>/fast?secs=N
 * while the pump runs to switch to fastIntervalSeconds for N seconds (so the
 * priming surge is visible). It expires on its own; secs=0 cancels at once.
 */

let CONFIG = {
    targetAddr: "e7:33:17:5e:27:12",
    hookUrl: "http://192.168.0.164:8001/hooks/solar?token=swahle-pump-hook",
    minIntervalSeconds: 15,
    fastIntervalSeconds: 1
};

let lastSent = 0;
let fastUntil = 0;

function nowSec()
{
    let sys = Shelly.getComponentStatus("sys");
    return (sys && typeof sys.unixtime === "number") ? sys.unixtime : 0;
}

function cb(event, result)
{
    if (event !== BLE.Scanner.SCAN_RESULT)
    {
        return;
    }

    if (result.addr !== CONFIG.targetAddr)
    {
        return;
    }

    if (typeof result.advData !== "string")
    {
        return;
    }

    let now = nowSec();
    let interval = (now < fastUntil) ? CONFIG.fastIntervalSeconds : CONFIG.minIntervalSeconds;
    if (now - lastSent < interval)
    {
        return;
    }
    lastSent = now;

    Shelly.call(
        "HTTP.Request",
        {
            method: "POST",
            url: CONFIG.hookUrl,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ addr: result.addr, rssi: result.rssi, adv_b64: btoa(result.advData) }),
            timeout: 5
        },
        function (res, err)
        {
            if (err !== 0)
            {
                print("shunt hook POST failed err=" + err);
            }
        }
    );
}

// "secs=NN" -> NN (digits only, capped at 600); anything else -> 0 (cancel).
function parseSecs(q)
{
    if (typeof q !== "string") return 0;
    let i = q.indexOf("secs=");
    if (i < 0) return 0;
    let n = 0;
    for (let k = i + 5; k < q.length; k++)
    {
        let c = q.charCodeAt(k) - 48;
        if (c < 0 || c > 9) break;
        n = n * 10 + c;
        if (n > 600) return 600;
    }
    return n;
}

HTTPServer.registerEndpoint("fast", function (req, res)
{
    let secs = parseSecs(req.query);
    let now = nowSec();
    fastUntil = secs > 0 ? now + secs : 0;
    res.code = 200;
    res.headers = [["Content-Type", "application/json"]];
    res.body = JSON.stringify({ fast_until: fastUntil, now: now });
    res.send();
});

let ok = BLE.Scanner.Start({ duration_ms: BLE.Scanner.INFINITE_SCAN, active: true });
print("SmartShunt relay: BLE.Scanner.Start ok=" + ok);
BLE.Scanner.Subscribe(cb);
print("SmartShunt relay: subscribed for " + CONFIG.targetAddr);
