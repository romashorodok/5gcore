require "minitest/autorun"
require "yaml"

ROOT = File.expand_path("..", __dir__)
COMPOSE = YAML.safe_load(
  File.read(File.join(ROOT, "docker-compose.yaml")),
  aliases: true
)

class ComposeContractTest < Minitest::Test
  OPEN5GS_SERVICES = %w[nrf scp amf smf upf ausf udm udr pcf nssf bsf].freeze
  UERANSIM_SERVICES = %w[
    subscriber-init ueransim-gnb ueransim-ue ueransim-ue-b
  ].freeze
  IMS_SERVICES = %w[ims-dns kamailio-init pcscf icscf scscf].freeze
  VOIP_SERVICES = %w[rtpengine ue-a-rtpengine ue-a-edge baresip-echo].freeze
  ADDRESSES = {
    "mongodb" => "10.33.0.2",
    "nrf" => "10.33.0.10",
    "scp" => "10.33.0.20",
    "amf" => "10.33.0.30",
    "smf" => "10.33.0.40",
    "upf" => "10.33.0.50",
    "ausf" => "10.33.0.60",
    "udm" => "10.33.0.70",
    "udr" => "10.33.0.80",
    "pcf" => "10.33.0.90",
    "nssf" => "10.33.0.100",
    "bsf" => "10.33.0.110",
    "pcscf" => "10.33.0.120",
    "icscf" => "10.33.0.121",
    "scscf" => "10.33.0.122",
    "ims-dns" => "10.33.0.123",
    "rtpengine" => "10.33.0.124"
  }.freeze

  def services
    COMPOSE.fetch("services")
  end

  def config(name)
    YAML.safe_load(File.read(File.join(ROOT, "config/open5gs/#{name}.yaml")))
  end

  def ueransim_config(name)
    YAML.safe_load(File.read(File.join(ROOT, "config/ueransim/#{name}.yaml")))
  end

  def test_exact_service_set
    assert_equal (["mongodb"] + OPEN5GS_SERVICES + UERANSIM_SERVICES +
      IMS_SERVICES + VOIP_SERVICES).sort,
      services.keys.sort
  end

  def test_mongodb_image_and_limits
    mongo = services.fetch("mongodb")
    assert_equal "docker.io/library/mongo:8.2.11-noble", mongo.fetch("image")
    assert_equal "1g", mongo.fetch("mem_limit")
    assert_equal 2.0, mongo.fetch("cpus")
  end

  def test_shared_open5gs_image_and_static_addresses
    ADDRESSES.each do |name, address|
      service = services.fetch(name)
      assert_equal address, service.fetch("networks").fetch("core").fetch("ipv4_address")
      next if name == "mongodb"

      expected_image = if name == "ims-dns"
        "ims-dns:alpine"
      elsif name == "rtpengine"
        "rtpengine:vendored"
      elsif IMS_SERVICES.include?(name)
        "kamailio:6.2.0-dev1-alpine"
      else
        "open5gs:2.8.0-alpine"
      end
      assert_equal expected_image, service.fetch("image")
    end
    assert_equal ADDRESSES.values.uniq, ADDRESSES.values
  end

  def test_ims_uses_separate_mongodb_database_and_static_chain
    scscf = File.read(File.join(ROOT, "config/kamailio/scscf.cfg"))
    assert_includes scscf, "mongodb://admin:admin@mongodb:27017/kamailio?authSource=admin"
    assert_includes scscf, 'modparam("ims_auth", "av_mode", 1)'
    assert_includes scscf, "pv_auth_check"
    assert_includes scscf, 'mongodb_find_one("imsdb", "kamailio", "ims_subscribers"'

    assert_equal({ "condition" => "service_healthy" },
      services.fetch("pcscf").fetch("depends_on").fetch("icscf"))
    assert_equal({ "condition" => "service_healthy" },
      services.fetch("icscf").fetch("depends_on").fetch("scscf"))
    assert_equal({ "condition" => "service_completed_successfully" },
      services.fetch("scscf").fetch("depends_on").fetch("kamailio-init"))
    assert_equal ["10.33.0.123"], services.fetch("pcscf").fetch("dns")
    assert_equal "service_healthy",
      services.dig("pcscf", "depends_on", "rtpengine", "condition")
  end

  def test_ran_ports_and_addresses
    assert_includes services.fetch("amf").fetch("ports"), "38412:38412/sctp"
    assert_equal "10.34.0.5",
      services.fetch("amf").fetch("networks").fetch("ran").fetch("ipv4_address")

    assert_includes services.fetch("upf").fetch("ports"), "2152:2152/udp"
    assert_equal "10.34.0.7",
      services.fetch("upf").fetch("networks").fetch("ran").fetch("ipv4_address")
  end

  def test_macos_override_removes_unsupported_sctp_publication
    override = File.read(File.join(ROOT, "docker-compose.macos.yaml"))
    assert_includes override, "ports: !reset []"
    assert_includes override, "privileged: true"
    assert_includes override, "mongo:7.0.12-jammy"
    assert_includes override, "mongodb-data-macos:/data/db"
    assert_includes override, "127.0.0.1:27017:27017"
    assert_includes override, "ueransim-ue:"
  end

  def test_upf_privileges_are_scoped
    upf = services.fetch("upf")
    assert_includes upf.fetch("cap_add"), "NET_ADMIN"
    assert_includes upf.fetch("devices"), "/dev/net/tun:/dev/net/tun"
    assert_equal "1", upf.fetch("sysctls").fetch("net.ipv4.ip_forward")
    assert_equal "1", upf.fetch("sysctls").fetch("net.ipv6.conf.all.forwarding")

    (OPEN5GS_SERVICES - ["upf"]).each do |name|
      refute services.fetch(name).key?("cap_add")
      refute services.fetch(name).key?("devices")
    end

    ue = services.fetch("ueransim-ue")
    assert_includes ue.fetch("cap_add"), "NET_ADMIN"
    assert_includes ue.fetch("devices"), "/dev/net/tun:/dev/net/tun"
    ue_b = services.fetch("ueransim-ue-b")
    assert_includes ue_b.fetch("cap_add"), "NET_ADMIN"
    assert_includes ue_b.fetch("devices"), "/dev/net/tun:/dev/net/tun"
  end

  def test_mongodb_authentication_uri
    expected = "mongodb://admin:admin@mongodb:27017/open5gs?authSource=admin"
    assert_equal expected, config("udr").fetch("db_uri")
    assert_equal expected, config("pcf").fetch("db_uri")
  end

  def test_control_plane_endpoints
    assert_equal "10.34.0.5",
      config("amf").dig("amf", "ngap", "server", 0, "address")
    assert_equal 38412,
      config("amf").dig("amf", "ngap", "server", 0, "port")
    assert_equal "10.34.0.7",
      config("upf").dig("upf", "gtpu", "server", 0, "address")
    assert_equal 2152,
      config("upf").dig("upf", "gtpu", "server", 0, "port")
    assert_equal "10.33.0.40",
      config("smf").dig("smf", "gtpu", "server", 0, "address")
    assert_equal 2152,
      config("smf").dig("smf", "gtpu", "server", 0, "port")
    assert_equal "10.33.0.50",
      config("smf").dig("smf", "pfcp", "client", "upf", 0, "address")
  end

  def test_lab_plmn_and_ue_subnets
    plmn = config("amf").dig("amf", "tai", 0, "plmn_id")
    assert_equal 999, plmn.fetch("mcc")
    assert_equal 70, plmn.fetch("mnc")
    assert_equal 1, config("amf").dig("amf", "tai", 0, "tac")
    assert_equal 1,
      config("amf").dig("amf", "plmn_support", 0, "s_nssai", 0, "sst")
    assert_equal 540, config("amf").dig("amf", "time", "t3512", "value")

    subnets = config("upf").dig("upf", "session").map { |session| session.fetch("subnet") }
    assert_equal ["10.45.0.0/16", "2001:db8:cafe::/48", "10.46.0.0/16"], subnets
  end

  def test_ueransim_static_configuration
    gnb = services.fetch("ueransim-gnb")
    ue = services.fetch("ueransim-ue")

    assert_equal "10.34.0.10",
      gnb.dig("networks", "ran", "ipv4_address")
    assert_equal "10.34.0.11",
      ue.dig("networks", "ran", "ipv4_address")

    gnb_config = ueransim_config("gnb")
    assert_equal "999", gnb_config.fetch("mcc")
    assert_equal "70", gnb_config.fetch("mnc")
    assert_equal 1, gnb_config.fetch("tac")
    assert_equal "10.34.0.10", gnb_config.fetch("linkIp")
    assert_equal "10.34.0.10", gnb_config.fetch("ngapIp")
    assert_equal "10.34.0.10", gnb_config.fetch("gtpIp")
    assert_equal "10.34.0.5",
      gnb_config.dig("amfConfigs", 0, "address")

    ue_config = ueransim_config("ue")
    assert_equal "imsi-999700000000001", ue_config.fetch("supi")
    assert_equal "465B5CE8B199B49FAA5F0A2EE238A6BC",
      ue_config.fetch("key")
    assert_equal "E8ED289DEBA952E4283B54E88E6183CA",
      ue_config.fetch("op")
    assert_equal "OPC", ue_config.fetch("opType")
    assert_equal "8000", ue_config.fetch("amf")
    assert_equal ["10.34.0.10"], ue_config.fetch("gnbSearchList")
    assert_equal "internet", ue_config.dig("sessions", 0, "apn")
    assert_equal 1, ue_config.dig("sessions", 0, "slice", "sst")

    ue_b_config = ueransim_config("ue-b")
    assert_equal "imsi-999700000000002", ue_b_config.fetch("supi")
    assert_equal "00112233445566778899AABBCCDDEEFF",
      ue_b_config.fetch("key")
    assert_equal "000102030405060708090A0B0C0D0E0F",
      ue_b_config.fetch("op")
  end

  def test_subscriber_seed_matches_ueransim
    seed = File.read(File.join(ROOT, "config/ueransim/subscriber.js"))
    assert_includes seed, 'imsi: "999700000000001"'
    assert_includes seed, 'k: "465B5CE8B199B49FAA5F0A2EE238A6BC"'
    assert_includes seed, 'opc: "E8ED289DEBA952E4283B54E88E6183CA"'
    assert_includes seed, 'imsi: "999700000000002"'
    assert_includes seed, 'k: "00112233445566778899AABBCCDDEEFF"'
    assert_includes seed, 'opc: "000102030405060708090A0B0C0D0E0F"'
    assert_includes seed, 'name: "internet"'
    assert_includes seed, "updateOne"
    assert_includes seed, "$setOnInsert"
    refute_includes seed, "replaceOne"
    assert services.fetch("ueransim-ue").dig(
      "depends_on", "subscriber-init", "condition"
    ) == "service_completed_successfully"
  end

  def test_core_and_simulator_startup_is_health_gated
    %w[scp amf smf ausf udm udr pcf nssf bsf upf
       ueransim-gnb ueransim-ue ueransim-ue-b].each do |name|
      assert services.fetch(name).key?("healthcheck"), "#{name} lacks a healthcheck"
    end

    assert_equal "service_healthy",
      services.dig("amf", "depends_on", "smf", "condition")
    assert_equal "service_healthy",
      services.dig("ueransim-gnb", "depends_on", "amf", "condition")
    assert_equal "service_healthy",
      services.dig("ueransim-ue", "depends_on", "ueransim-gnb", "condition")
  end

  def test_voip_media_services_share_ue_namespaces
    assert_equal "service:ueransim-ue",
      services.dig("ue-a-edge", "network_mode")
    assert_equal "service:ueransim-ue",
      services.dig("ue-a-rtpengine", "network_mode")
    assert_equal "service:ueransim-ue-b",
      services.dig("baresip-echo", "network_mode")
    assert_includes services.dig("ueransim-ue", "ports"),
      "127.0.0.1:5070:5070/udp"
  end
end
