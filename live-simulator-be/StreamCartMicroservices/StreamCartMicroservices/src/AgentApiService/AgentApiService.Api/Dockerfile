FROM mcr.microsoft.com/dotnet/sdk:8.0 AS build
WORKDIR /src
COPY AgentApiService/AgentApiService.Api/AgentApiService.Api.csproj AgentApiService/AgentApiService.Api/
COPY AgentApiService/AgentApiService.Application/AgentApiService.Application.csproj AgentApiService/AgentApiService.Application/
COPY AgentApiService/AgentApiService.Infrastructure/AgentApiService.Infrastructure.csproj AgentApiService/AgentApiService.Infrastructure/
COPY Shared/Shared.Common/Shared.Common.csproj Shared/Shared.Common/
RUN dotnet restore AgentApiService/AgentApiService.Api/AgentApiService.Api.csproj
COPY AgentApiService/ AgentApiService/
COPY Shared/Shared.Common/ Shared/Shared.Common/
RUN dotnet publish AgentApiService/AgentApiService.Api/AgentApiService.Api.csproj -c Release --no-restore -o /app

FROM mcr.microsoft.com/dotnet/aspnet:8.0
WORKDIR /app
ENV ASPNETCORE_HTTP_PORTS=80
EXPOSE 80
COPY --from=build /app .
ENTRYPOINT ["dotnet", "AgentApiService.Api.dll"]
