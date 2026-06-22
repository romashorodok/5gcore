const subscriber = {
  schema_version: NumberInt(1),
  imsi: "999700000000001",
  msisdn: [],
  imeisv: [],
  mme_host: [],
  mme_realm: [],
  purge_flag: [],
  security: {
    k: "465B5CE8B199B49FAA5F0A2EE238A6BC",
    op: null,
    opc: "E8ED289DEBA952E4283B54E88E6183CA",
    amf: "8000"
  },
  ambr: {
    downlink: { value: NumberInt(1000000000), unit: NumberInt(0) },
    uplink: { value: NumberInt(1000000000), unit: NumberInt(0) }
  },
  slice: [{
    _id: new ObjectId(),
    sst: NumberInt(1),
    default_indicator: true,
    session: [{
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
    }]
  }],
  access_restriction_data: NumberInt(32),
  subscriber_status: NumberInt(0),
  operator_determined_barring: NumberInt(0),
  network_access_mode: NumberInt(0),
  subscribed_rau_tau_timer: NumberInt(12),
  __v: NumberInt(0)
};

const result = db.subscribers.updateOne(
  { imsi: subscriber.imsi },
  { $setOnInsert: subscriber },
  { upsert: true }
);

const imsSession = {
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
  pcc_rule: []
};

const imsResult = db.subscribers.updateOne(
  {
    imsi: subscriber.imsi,
    "slice.session.name": { $ne: "ims" }
  },
  { $push: { "slice.$[slice].session": imsSession } },
  { arrayFilters: [{ "slice.sst": NumberInt(1) }] }
);

printjson({
  subscriber: subscriber.imsi,
  matched: result.matchedCount,
  modified: result.modifiedCount,
  upserted: result.upsertedId,
  preserved_existing: result.matchedCount === 1,
  ims_session_added: imsResult.modifiedCount === 1
});
