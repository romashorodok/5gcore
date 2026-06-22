const kamailio = db.getSiblingDB("kamailio");

kamailio.getCollection("version").updateOne(
  { table_name: "location" },
  { $set: { table_version: NumberInt(9) } },
  { upsert: true }
);

kamailio.ims_subscribers.updateOne(
  { impi: "999700000000001" },
  {
    $set: {
      impi: "999700000000001",
      impu: "sip:999700000000001@ims.test",
      key: "465B5CE8B199B49FAA5F0A2EE238A6BC",
      opc: "E8ED289DEBA952E4283B54E88E6183CA",
      amf: "8000",
      enabled: true
    }
  },
  { upsert: true }
);

kamailio.ims_subscribers.createIndex({ impi: 1 }, { unique: true });
kamailio.location.createIndex({ ruid: 1 }, { unique: true });

printjson({
  database: "kamailio",
  subscriber: "999700000000001",
  realm: "ims.test"
});
