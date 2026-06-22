const kamailio = db.getSiblingDB("kamailio");

kamailio.getCollection("version").updateOne(
  { table_name: "location" },
  { $set: { table_version: NumberInt(9) } },
  { upsert: true }
);

[
  {
    impi: "999700000000001",
    impu: "sip:999700000000001@ims.test",
    key: "465B5CE8B199B49FAA5F0A2EE238A6BC",
    opc: "E8ED289DEBA952E4283B54E88E6183CA",
    sip_password: "voice-001"
  },
  {
    impi: "999700000000002",
    impu: "sip:999700000000002@ims.test",
    key: "00112233445566778899AABBCCDDEEFF",
    opc: "000102030405060708090A0B0C0D0E0F",
    sip_password: "voice-002"
  }
].forEach((subscriber) => {
  kamailio.ims_subscribers.updateOne(
    { impi: subscriber.impi },
    {
      $set: {
        ...subscriber,
        amf: "8000",
        auth_type: "digest",
        enabled: true
      }
    },
    { upsert: true }
  );
});

kamailio.ims_subscribers.createIndex({ impi: 1 }, { unique: true });
kamailio.location.createIndex({ ruid: 1 }, { unique: true });

printjson({
  database: "kamailio",
  subscribers: ["999700000000001", "999700000000002"],
  realm: "ims.test"
});
