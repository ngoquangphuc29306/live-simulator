using System;
using Microsoft.EntityFrameworkCore.Migrations;

#nullable disable

namespace AgentApiService.Infrastructure.Migrations
{
    /// <inheritdoc />
    public partial class Init : Migration
    {
        /// <inheritdoc />
        protected override void Up(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.EnsureSchema(
                name: "agent_api");

            migrationBuilder.CreateTable(
                name: "agent_apps",
                schema: "agent_api",
                columns: table => new
                {
                    id = table.Column<string>(type: "character varying(128)", maxLength: 128, nullable: false),
                    name = table.Column<string>(type: "text", nullable: false),
                    client_secret_hash = table.Column<string>(type: "character varying(64)", maxLength: 64, nullable: false),
                    redirect_uri = table.Column<string>(type: "text", nullable: false),
                    is_active = table.Column<bool>(type: "boolean", nullable: false)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_agent_apps", x => x.id);
                });

            migrationBuilder.CreateTable(
                name: "agent_grants",
                schema: "agent_api",
                columns: table => new
                {
                    id = table.Column<Guid>(type: "uuid", nullable: false),
                    app_id = table.Column<string>(type: "character varying(128)", nullable: false),
                    account_id = table.Column<Guid>(type: "uuid", nullable: false),
                    token_hash = table.Column<string>(type: "character varying(64)", maxLength: 64, nullable: false),
                    scopes = table.Column<string[]>(type: "text[]", nullable: false),
                    max_order_total_vnd = table.Column<long>(type: "bigint", nullable: false),
                    max_orders_per_day = table.Column<int>(type: "integer", nullable: false),
                    allowed_payment_methods = table.Column<string[]>(type: "text[]", nullable: false),
                    max_comments_per_live_per_minute = table.Column<int>(type: "integer", nullable: false),
                    created_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: false),
                    expires_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: false),
                    revoked_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: true)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_agent_grants", x => x.id);
                    table.ForeignKey(
                        name: "FK_agent_grants_agent_apps_app_id",
                        column: x => x.app_id,
                        principalSchema: "agent_api",
                        principalTable: "agent_apps",
                        principalColumn: "id",
                        onDelete: ReferentialAction.Cascade);
                });

            migrationBuilder.CreateTable(
                name: "connect_codes",
                schema: "agent_api",
                columns: table => new
                {
                    code_hash = table.Column<string>(type: "character varying(64)", maxLength: 64, nullable: false),
                    app_id = table.Column<string>(type: "character varying(128)", nullable: false),
                    account_id = table.Column<Guid>(type: "uuid", nullable: false),
                    scopes = table.Column<string[]>(type: "text[]", nullable: false),
                    limits = table.Column<string>(type: "jsonb", nullable: false),
                    expires_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: false),
                    used_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: true)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_connect_codes", x => x.code_hash);
                    table.ForeignKey(
                        name: "FK_connect_codes_agent_apps_app_id",
                        column: x => x.app_id,
                        principalSchema: "agent_api",
                        principalTable: "agent_apps",
                        principalColumn: "id",
                        onDelete: ReferentialAction.Cascade);
                });

            migrationBuilder.CreateTable(
                name: "grant_orders",
                schema: "agent_api",
                columns: table => new
                {
                    operation_id = table.Column<string>(type: "character varying(256)", maxLength: 256, nullable: false),
                    grant_id = table.Column<Guid>(type: "uuid", nullable: false),
                    live_id = table.Column<Guid>(type: "uuid", nullable: false),
                    order_id = table.Column<Guid>(type: "uuid", nullable: true),
                    status = table.Column<string>(type: "text", nullable: false),
                    created_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: false)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_grant_orders", x => x.operation_id);
                    table.ForeignKey(
                        name: "FK_grant_orders_agent_grants_grant_id",
                        column: x => x.grant_id,
                        principalSchema: "agent_api",
                        principalTable: "agent_grants",
                        principalColumn: "id",
                        onDelete: ReferentialAction.Cascade);
                });

            migrationBuilder.CreateTable(
                name: "idempotency_keys",
                schema: "agent_api",
                columns: table => new
                {
                    grant_id = table.Column<Guid>(type: "uuid", nullable: false),
                    key = table.Column<string>(type: "character varying(256)", maxLength: 256, nullable: false),
                    request_hash = table.Column<string>(type: "character varying(64)", maxLength: 64, nullable: false),
                    status = table.Column<string>(type: "text", nullable: false),
                    response = table.Column<string>(type: "text", nullable: true),
                    created_at = table.Column<DateTime>(type: "timestamp with time zone", nullable: false)
                },
                constraints: table =>
                {
                    table.PrimaryKey("PK_idempotency_keys", x => new { x.grant_id, x.key });
                    table.ForeignKey(
                        name: "FK_idempotency_keys_agent_grants_grant_id",
                        column: x => x.grant_id,
                        principalSchema: "agent_api",
                        principalTable: "agent_grants",
                        principalColumn: "id",
                        onDelete: ReferentialAction.Cascade);
                });

            migrationBuilder.CreateIndex(
                name: "IX_agent_grants_account_id",
                schema: "agent_api",
                table: "agent_grants",
                column: "account_id");

            migrationBuilder.CreateIndex(
                name: "IX_agent_grants_app_id",
                schema: "agent_api",
                table: "agent_grants",
                column: "app_id");

            migrationBuilder.CreateIndex(
                name: "IX_agent_grants_token_hash",
                schema: "agent_api",
                table: "agent_grants",
                column: "token_hash",
                unique: true);

            migrationBuilder.CreateIndex(
                name: "IX_connect_codes_app_id",
                schema: "agent_api",
                table: "connect_codes",
                column: "app_id");

            migrationBuilder.CreateIndex(
                name: "IX_grant_orders_grant_id_created_at",
                schema: "agent_api",
                table: "grant_orders",
                columns: new[] { "grant_id", "created_at" });

            migrationBuilder.CreateIndex(
                name: "IX_grant_orders_grant_id_order_id",
                schema: "agent_api",
                table: "grant_orders",
                columns: new[] { "grant_id", "order_id" });

            migrationBuilder.CreateIndex(
                name: "IX_idempotency_keys_created_at",
                schema: "agent_api",
                table: "idempotency_keys",
                column: "created_at");
        }

        /// <inheritdoc />
        protected override void Down(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropTable(
                name: "connect_codes",
                schema: "agent_api");

            migrationBuilder.DropTable(
                name: "grant_orders",
                schema: "agent_api");

            migrationBuilder.DropTable(
                name: "idempotency_keys",
                schema: "agent_api");

            migrationBuilder.DropTable(
                name: "agent_grants",
                schema: "agent_api");

            migrationBuilder.DropTable(
                name: "agent_apps",
                schema: "agent_api");
        }
    }
}
