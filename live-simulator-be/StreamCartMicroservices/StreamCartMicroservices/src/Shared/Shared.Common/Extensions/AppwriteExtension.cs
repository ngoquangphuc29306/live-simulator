    using Microsoft.Extensions.Configuration;
    using Microsoft.Extensions.DependencyInjection;
    using Shared.Common.Services.Appwrite;
    using Shared.Common.Services.Email;
    using Shared.Common.Settings;
    using System;
    using System.Collections.Generic;
    using System.Linq;
    using System.Text;
    using System.Threading.Tasks;

    namespace Shared.Common.Extensions
    {
        public static class AppwriteExtension
        {
            public static IServiceCollection AddAppwriteServices(this IServiceCollection services, IConfiguration configuration)
            {
                var appwriteSettingsSection = configuration.GetSection($"{nameof(AppSettings.AppwriteSetting)}");
                services.Configure<AppwriteSetting>(appwriteSettingsSection);

                var bucket = configuration["S3_BUCKET"];
                if (string.IsNullOrWhiteSpace(bucket))
                {
                    services.AddHttpClient<IAppwriteService,AppwriteService>();
                    return services;
                }

                // Credentials come from the server's IAM role; the region from AWS_REGION.
                var publicBaseUrl = configuration["PUBLIC_BASE_URL"]
                    ?? throw new InvalidOperationException("PUBLIC_BASE_URL is required with S3_BUCKET");
                services.AddSingleton(_ => new S3ImageStorage(new Amazon.S3.AmazonS3Client(), bucket, publicBaseUrl));
                services.AddSingleton<IAppwriteService>(p => p.GetRequiredService<S3ImageStorage>());

                return services;
            }
        }
    }
