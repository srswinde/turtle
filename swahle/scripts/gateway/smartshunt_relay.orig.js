/* Swahle BLU Gateway - Victron SmartShunt Instant Readout relay
 * Forwards the raw (still-encrypted) BLE advertisement for one Victron MAC to
 * the swahle web app's /hooks/solar webhook, which does the AES-CTR decrypt +
 * parse (swahle/modules/solar/victron.py). The gateway never sees plaintext.
 */

let CONFIG = {
    targetAddr: "e7:33:17:5e:27:12",
    hookUrl: "http://192.168.0.164:8001/hooks/solar?token=swahle-pump-hook",
    minIntervalSeconds: 15
};

let lastSent = 0;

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

    let sys = Shelly.getComponentStatus("sys");
    let now = (sys && typeof sys.unixtime === "number") ? sys.unixtime : 0;
    if (now - lastSent < CONFIG.minIntervalSeconds)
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

let ok = BLE.Scanner.Start({ duration_ms: BLE.Scanner.INFINITE_SCAN, active: true });
print("SmartShunt relay: BLE.Scanner.Start ok=" + ok);
BLE.Scanner.Subscribe(cb);
print("SmartShunt relay: subscribed for " + CONFIG.targetAddr);

