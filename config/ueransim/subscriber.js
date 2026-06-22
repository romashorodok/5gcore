const subscribers = [
  {
    imsi: "999700000000001",
    k: "465B5CE8B199B49FAA5F0A2EE238A6BC",
    opc: "E8ED289DEBA952E4283B54E88E6183CA"
  },
  {
    imsi: "999700000000002",
    k: "00112233445566778899AABBCCDDEEFF",
    opc: "000102030405060708090A0B0C0D0E0F"
  }
];

function internetSession() {
  return {
    _id: new ObjectId(),
    name: "internet",
    type: NumberInt(3),
    qos: {
      index: NumberInt(9),
      arp: {
        priority_level: NumberInt(8),
        pre_emption_capability: NumberInt(1),
        pre_emption_vulnerability: NumberInt(1)
      }
    },
    ambr: {
      downlink: { value: NumberInt(1000000000), unit: NumberInt(0) },
      uplink: { value: NumberInt(1000000000), unit: NumberInt(0) }
    },
    pcc_rule: []
  };
}

function imsSession() {
  return {
    _id: new ObjectId(),
    name: "ims",
    type: NumberInt(1),
    qos: {
      index: NumberInt(5),
      arp: {
        priority_level: NumberInt(1),
        pre_emption_capability: NumberInt(1),
        pre_emption_vulnerability: NumberInt(1)
      }
    },
    ambr: {
      downlink: { value: NumberInt(3850000), unit: NumberInt(0) },
      uplink: { value: NumberInt(1530000), unit: NumberInt(0) }
    },
    pcc_rule: [{
      flow: [
        {
          direction: NumberInt(1),
          description: "permit out udp from any 49000-49999 to any"
        },
        {
          direction: NumberInt(2),
          description: "permit out udp from any to any 49000-49999"
        }
      ],
      qos: {
        index: NumberInt(1),
        arp: {
          priority_level: NumberInt(1),
          pre_emption_capability: NumberInt(1),
          pre_emption_vulnerability: NumberInt(1)
        },
        mbr: {
          downlink: { value: NumberInt(128000), unit: NumberInt(0) },
          uplink: { value: NumberInt(128000), unit: NumberInt(0) }
        },
        gbr: {
          downlink: { value: NumberInt(128000), unit: NumberInt(0) },
          uplink: { value: NumberInt(128000), unit: NumberInt(0) }
        }
      }
    }]
  };
}

subscribers.forEach(({ imsi, k, opc }) => {
  const subscriber = {
    schema_version: NumberInt(1),
    imsi,
    msisdn: [],
    imeisv: [],
    mme_host: [],
    mme_realm: [],
    purge_flag: [],
    security: { k, op: null, opc, amf: "8000" },
    ambr: {
      downlink: { value: NumberInt(1000000000), unit: NumberInt(0) },
      uplink: { value: NumberInt(1000000000), unit: NumberInt(0) }
    },
    slice: [{
      _id: new ObjectId(),
      sst: NumberInt(1),
      default_indicator: true,
      session: [internetSession(), imsSession()]
    }],
    access_restriction_data: NumberInt(32),
    subscriber_status: NumberInt(0),
    operator_determined_barring: NumberInt(0),
    network_access_mode: NumberInt(0),
    subscribed_rau_tau_timer: NumberInt(12),
    __v: NumberInt(0)
  };

  const result = db.subscribers.updateOne(
    { imsi },
    {
      $set: {
        security: subscriber.security,
        slice: subscriber.slice,
        ambr: subscriber.ambr
      },
      $setOnInsert: {
        schema_version: subscriber.schema_version,
        imsi: subscriber.imsi,
        msisdn: subscriber.msisdn,
        imeisv: subscriber.imeisv,
        mme_host: subscriber.mme_host,
        mme_realm: subscriber.mme_realm,
        purge_flag: subscriber.purge_flag,
        access_restriction_data: subscriber.access_restriction_data,
        subscriber_status: subscriber.subscriber_status,
        operator_determined_barring: subscriber.operator_determined_barring,
        network_access_mode: subscriber.network_access_mode,
        subscribed_rau_tau_timer: subscriber.subscribed_rau_tau_timer,
        __v: subscriber.__v
      }
    },
    { upsert: true }
  );

  printjson({
    subscriber: imsi,
    matched: result.matchedCount,
    modified: result.modifiedCount,
    upserted: result.upsertedId
  });
});
